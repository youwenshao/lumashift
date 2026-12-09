"""Unit tests for penumbrad core math, parsers, photometry, and fusion hysteresis."""

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import penumbrad.theme as theme_mod
from penumbrad.config import Config, load_config, save_config
from penumbrad.fusion import OverrideReason, SignalSnapshot, evaluate_fusion
from penumbrad.solar import next_solar_transition_secs, solar_elevation_deg, solar_score
from penumbrad.theme import (
    THEME_APPLY_FLAGS,
    THEME_APPLY_IGNORE_COLOR,
    ThemeStage,
    build_stage_theme_content,
)
from penumbrad.weather import WeatherReading, overcast_factor, parse_open_meteo_current
from penumbrad.webcam import WebcamReading, analyze_y_plane, compute_apex_lux


class TestPenumbrad(unittest.TestCase):
    def test_noaa_solar_elevation_equinox_shanghai(self):
        # 2026-03-20 04:14 UTC is solar noon near 121.47E; latitude 31.23N -> elev ~ 58.8 deg
        noon_ts = datetime(2026, 3, 20, 4, 14, tzinfo=timezone.utc).timestamp()
        elev_noon = solar_elevation_deg(noon_ts, 31.2304, 121.4737)
        self.assertGreater(elev_noon, 57.5)
        self.assertLess(elev_noon, 60.5)

        # Midnight at 121.47E (~16:14 UTC) -> deep negative elevation
        mid_ts = datetime(2026, 3, 20, 16, 14, tzinfo=timezone.utc).timestamp()
        elev_mid = solar_elevation_deg(mid_ts, 31.2304, 121.4737)
        self.assertLess(elev_mid, -55.0)

        nxt = next_solar_transition_secs(mid_ts, 31.2304, 121.4737)
        self.assertGreater(nxt, 3600.0)
        self.assertLess(nxt, 43200.0)
        self.assertEqual(solar_score(15.0, -4.0, 12.0), 1.0)
        self.assertEqual(solar_score(-6.0, -4.0, 12.0), 0.0)

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            cfg = Config()
            cfg.location.city = "Shanghai, China"
            cfg.location.latitude = 31.2304
            cfg.location.longitude = 121.4737
            cfg.location.configured = True
            cfg.webcam.calibration_k = 24.5
            save_config(cfg, p)

            loaded = load_config(p, create_if_missing=False)
            self.assertEqual(loaded.location.city, "Shanghai, China")
            self.assertTrue(loaded.location.configured)
            self.assertAlmostEqual(loaded.webcam.calibration_k, 24.5, places=2)
            self.assertEqual(loaded.webcam.min_battery_percent, 50)

    def test_open_meteo_current_vs_units(self):
        # Ensure parser reads from "current" and NOT "current_units"
        sample = (
            b'{"latitude":31.25,"current_units":{"time":"iso8601","cloud_cover":"%",'
            b'"shortwave_radiation":"W/m2","is_day":""},'
            b'"current":{"time":"2026-12-04T12:00","cloud_cover":88,"shortwave_radiation":110.5,"is_day":1}}'
        )
        wr = parse_open_meteo_current(sample, now_unix=1000.0)
        self.assertIsNotNone(wr)
        self.assertAlmostEqual(wr.cloud_cover_pct, 88.0)
        self.assertAlmostEqual(wr.shortwave_w_m2, 110.5)
        self.assertTrue(wr.is_day)

        att_overcast = overcast_factor(35.0, wr.cloud_cover_pct, wr.shortwave_w_m2, 0.38)
        att_clear = overcast_factor(35.0, 0.0, 600.0, 0.38)
        self.assertLess(att_overcast, 0.78)
        self.assertGreater(att_clear, 0.95)

    def test_webcam_border_mask_occlusion_and_apex_lux(self):
        cfg = Config().webcam
        # Synthetic 80x60 NV12 Y-plane: bright center face (240), dark room border (40)
        w, h = 80, 60
        y_plane = bytearray([40] * (w * h))
        for r in range(20, 55):
            for c in range(20, 60):
                y_plane[r * w + c] = 240
        mean_y, std_y, p05, p95 = analyze_y_plane(y_plane, w, h, w, 1)
        self.assertLess(mean_y, 60.0)  # center glare must be masked out!

        # Closed ThinkShutter: flat near-zero frame
        closed = compute_apex_lux(3.0, 0.4, 2.0, 4.0, 0.03, 800.0, cfg, 70, ThemeStage.LIGHT)
        self.assertEqual(closed.status, "shutter_closed")

        # Bright office vs dark room APEX check
        bright = compute_apex_lux(128.0, 22.0, 60.0, 200.0, 1.0 / 60.0, 100.0, cfg, 80, ThemeStage.LIGHT)
        dim = compute_apex_lux(90.0, 18.0, 40.0, 150.0, 1.0 / 15.0, 800.0, cfg, 30, ThemeStage.LIGHT)
        self.assertEqual(bright.status, "ok")
        self.assertEqual(bright.tier, "Metadata")
        self.assertGreater(bright.lux_net, 150.0)
        self.assertGreater(bright.score, 0.75)
        self.assertLess(dim.lux_net, 15.0)
        self.assertLess(dim.score, 0.15)

    def test_fusion_hysteresis_and_oled_battery_guard(self):
        cfg = Config()
        cfg.location.latitude = 31.2304
        cfg.location.longitude = 121.4737
        noon_ts = datetime(2026, 6, 20, 4, 14, tzinfo=timezone.utc).timestamp()

        # Bright midday -> LIGHT
        snap_day = SignalSnapshot(
            now_unix=noon_ts,
            brightness_pct=85,
            on_ac=True,
            battery_pct=90,
            energy_saver=False,
            weather=WeatherReading(10.0, 800.0, True, noon_ts),
            webcam=WebcamReading(status="ok", score=0.92, timestamp=noon_ts),
        )
        bd1 = evaluate_fusion(snap_day, cfg, ThemeStage.DARK)
        self.assertEqual(bd1.target_stage, ThemeStage.LIGHT)

        # Hysteresis deadband between 0.62 and 0.72: LIGHT stays LIGHT, TWILIGHT stays TWILIGHT
        snap_deadband = SignalSnapshot(
            now_unix=noon_ts,
            brightness_pct=50,
            on_ac=True,
            battery_pct=90,
            energy_saver=False,
            weather=WeatherReading(90.0, 120.0, True, noon_ts),  # sky ~ 0.65
            webcam=WebcamReading(status="ok", score=0.70, timestamp=noon_ts),
        )
        self.assertEqual(evaluate_fusion(snap_deadband, cfg, ThemeStage.LIGHT).target_stage, ThemeStage.LIGHT)
        self.assertEqual(evaluate_fusion(snap_deadband, cfg, ThemeStage.TWILIGHT).target_stage, ThemeStage.TWILIGHT)

        # OLED battery guard forces DARK below 30% on battery even at noon
        snap_low_bat = SignalSnapshot(
            now_unix=noon_ts,
            brightness_pct=85,
            on_ac=False,
            battery_pct=25,
            energy_saver=False,
        )
        bd_bat = evaluate_fusion(snap_low_bat, cfg, ThemeStage.LIGHT)
        self.assertTrue(bd_bat.battery_guard_active)
        self.assertEqual(bd_bat.target_stage, ThemeStage.DARK)

        # Manual override wins until cleared
        bd_man = evaluate_fusion(
            snap_low_bat,
            cfg,
            ThemeStage.LIGHT,
            OverrideReason.MANUAL_CLI,
            ThemeStage.TWILIGHT,
        )
        self.assertEqual(bd_man.target_stage, ThemeStage.TWILIGHT)

    def test_build_stage_theme_content_minimal(self):
        expected = {
            ThemeStage.LIGHT: ("SystemMode=Light", "AppMode=Light"),
            ThemeStage.TWILIGHT: ("SystemMode=Dark", "AppMode=Light"),
            ThemeStage.DARK: ("SystemMode=Dark", "AppMode=Dark"),
        }
        for stage, (sys_line, app_line) in expected.items():
            content = build_stage_theme_content(None, stage)
            self.assertIn("[VisualStyles]", content)
            self.assertIn("Aero.msstyles", content)
            self.assertIn(sys_line, content)
            self.assertIn(app_line, content)
            self.assertIn("[MasterThemeSelector]", content)
            self.assertIn("MTSM=RJSPBS", content)

    def test_build_stage_theme_content_preserves_existing_sections(self):
        base = "\r\n".join([
            "; User custom theme",
            "[Theme]",
            "DisplayName=@%SystemRoot%\\System32\\themeui.dll,-2016",
            "",
            r"[Control Panel\Desktop]",
            r"Wallpaper=C:\Users\test\wall.jpg",
            "TileWallpaper=0",
            "",
            "[VisualStyles]",
            r"Path=%SystemRoot%\resources\themes\Aero\Aero.msstyles",
            "ColorStyle=NormalColor",
            "Size=NormalSize",
            "SystemMode=Light",
            "AppMode=Light",
            "",
            r"[Control Panel\Cursors]",
            r"Arrow=%SystemRoot%\cursors\aero_arrow.cur",
            "",
            "[MasterThemeSelector]",
            "MTSM=RJSPBS",
            "",
        ])
        out = build_stage_theme_content(base, ThemeStage.TWILIGHT)
        self.assertIn(r"Wallpaper=C:\Users\test\wall.jpg", out)
        self.assertIn(r"Arrow=%SystemRoot%\cursors\aero_arrow.cur", out)
        self.assertIn("; User custom theme", out)
        self.assertIn(r"Path=%SystemRoot%\resources\themes\Aero\Aero.msstyles", out)
        self.assertIn("SystemMode=Dark", out)
        self.assertIn("AppMode=Light", out)
        self.assertEqual(out.count("SystemMode="), 1)
        self.assertEqual(out.count("AppMode="), 1)

    def test_apply_theme_primary_and_fallback(self):
        dummy_path = Path("penumbrad_twilight.theme")

        # 1. No-op when current flags already match target
        with (
            patch.object(theme_mod, "read_current_theme", return_value=(0, 1)),
            patch.object(theme_mod, "_apply_via_theme_manager2") as mock_tm2,
            patch.object(theme_mod, "_write_personalize_flags") as mock_reg,
            patch.object(theme_mod, "_broadcast_theme_change") as mock_bcast,
        ):
            self.assertFalse(theme_mod.apply_theme(ThemeStage.TWILIGHT))
            mock_tm2.assert_not_called()
            mock_reg.assert_not_called()
            mock_bcast.assert_not_called()

        # 2. Happy path via IThemeManager2 skips registry fallback
        with (
            patch.object(theme_mod, "read_current_theme", side_effect=[(1, 1), (0, 1), (0, 1)]),
            patch.object(theme_mod, "_write_stage_theme_file", return_value=dummy_path),
            patch.object(theme_mod, "_apply_via_theme_manager2", return_value=True) as mock_tm2,
            patch.object(theme_mod, "_write_personalize_flags") as mock_reg,
            patch.object(theme_mod, "_broadcast_theme_change") as mock_bcast,
        ):
            self.assertTrue(theme_mod.apply_theme(ThemeStage.TWILIGHT))
            mock_tm2.assert_called_once_with(dummy_path, THEME_APPLY_FLAGS)
            mock_reg.assert_not_called()
            mock_bcast.assert_called_once()

        # 3. Retry without THEME_APPLY_IGNORE_COLOR if first AddAndSelectTheme leaves flags unchanged
        with (
            patch.object(theme_mod, "read_current_theme", side_effect=[(1, 1), (1, 1), (0, 1)]),
            patch.object(theme_mod, "_write_stage_theme_file", return_value=dummy_path),
            patch.object(theme_mod, "_apply_via_theme_manager2", side_effect=[True, True]) as mock_tm2,
            patch.object(theme_mod, "_write_personalize_flags") as mock_reg,
            patch.object(theme_mod, "_broadcast_theme_change") as mock_bcast,
        ):
            self.assertTrue(theme_mod.apply_theme(ThemeStage.TWILIGHT))
            self.assertEqual(mock_tm2.call_count, 2)
            self.assertEqual(mock_tm2.call_args_list[0].args, (dummy_path, THEME_APPLY_FLAGS))
            self.assertEqual(
                mock_tm2.call_args_list[1].args,
                (dummy_path, THEME_APPLY_FLAGS & ~THEME_APPLY_IGNORE_COLOR),
            )
            mock_reg.assert_not_called()
            mock_bcast.assert_called_once()

        # 4. Fallback writes registry flags and broadcasts when IThemeManager2 fails
        with (
            patch.object(theme_mod, "read_current_theme", side_effect=[(1, 1), (1, 1)]),
            patch.object(theme_mod, "_write_stage_theme_file", return_value=dummy_path),
            patch.object(theme_mod, "_apply_via_theme_manager2", return_value=False) as mock_tm2,
            patch.object(theme_mod, "_write_personalize_flags") as mock_reg,
            patch.object(theme_mod, "_broadcast_theme_change") as mock_bcast,
        ):
            self.assertTrue(theme_mod.apply_theme(ThemeStage.TWILIGHT))
            mock_tm2.assert_called_once_with(dummy_path, THEME_APPLY_FLAGS)
            mock_reg.assert_called_once_with(0, 1)
            mock_bcast.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
