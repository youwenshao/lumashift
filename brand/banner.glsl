#version 300 es
precision highp float;

// penumbrad — one picture.
// An extended circular source behind a straight occluder. The occluder touches
// the wall off the left edge, so the shadow enters sharp and opens across the
// frame. Luminance is the visible fraction of that disc (circular-segment
// integral), not a screen-space stripe.
//
// The daemon's deadbands are widths in that luminance:
//   [0.34, 0.44] holds Dark or Twilight
//   [0.62, 0.72] holds Twilight or Light
// Ordered dither lives only there, where the state has not committed.
// Amber is the single contour V = 0.44, the rising release from Dark.

uniform vec2 u_resolution;
uniform vec2 u_contact;
uniform vec2 u_dir_plane;
uniform float u_spread;
uniform int u_light_mode;
uniform int u_has_plate;
uniform sampler2D u_plate;

in vec2 v_uv;
out vec4 fragColor;

const vec3 AMBER = vec3(1.0000, 0.6235, 0.1098); // #FF9F1C

float luma(vec3 c) {
  return dot(c, vec3(0.2126, 0.7152, 0.0722));
}

float hash(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

float valueNoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  float a = hash(i);
  float b = hash(i + vec2(1.0, 0.0));
  float c = hash(i + vec2(0.0, 1.0));
  float d = hash(i + vec2(1.0, 1.0));
  return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

float bayer8(ivec2 p) {
  int x = p.x & 7;
  int y = p.y & 7;
  int i = y * 8 + x;
  const float m[64] = float[64](
     0.0, 32.0,  8.0, 40.0,  2.0, 34.0, 10.0, 42.0,
    48.0, 16.0, 56.0, 24.0, 50.0, 18.0, 58.0, 26.0,
    12.0, 44.0,  4.0, 36.0, 14.0, 46.0,  6.0, 38.0,
    60.0, 28.0, 52.0, 20.0, 62.0, 30.0, 54.0, 22.0,
     3.0, 35.0, 11.0, 43.0,  1.0, 33.0,  9.0, 41.0,
    51.0, 19.0, 59.0, 27.0, 49.0, 17.0, 57.0, 25.0,
    15.0, 47.0,  7.0, 39.0, 13.0, 45.0,  5.0, 37.0,
    63.0, 31.0, 55.0, 23.0, 61.0, 29.0, 53.0, 21.0
  );
  return (m[i] + 0.5) / 64.0;
}

// Fraction of a unit disc on the lit side of a chord.
// s = -1 at the umbra limit, 0 at half, +1 at full light.
float discVisible(float s) {
  float d = clamp(-s, -1.0, 1.0);
  float covered = acos(d) - d * sqrt(max(0.0, 1.0 - d * d));
  return covered / 3.141592653589793;
}

void main() {
  vec2 uv = vec2(v_uv.x, 1.0 - v_uv.y);
  vec2 px = vec2(gl_FragCoord.x, u_resolution.y - gl_FragCoord.y);
  float aspect = u_resolution.x / max(1.0, u_resolution.y);

  vec2 plane = vec2(uv.x * aspect, uv.y);
  vec2 origin = vec2(u_contact.x * aspect, u_contact.y);
  vec2 dir = normalize(u_dir_plane);
  vec2 nLight = vec2(-dir.y, dir.x);
  if (nLight.y > 0.0) nLight = -nLight;

  float along = dot(plane - origin, dir);
  float across = dot(plane - origin, nLight);
  float w = max(along, 0.0) * u_spread + 1.0e-3;
  float s = across / w;
  float V = discVisible(clamp(s, -1.0, 1.0));

  if (u_has_plate == 1) {
    V = luma(texture(u_plate, vec2(uv.x, 1.0 - uv.y)).rgb);
  }

  // Plaster in wall space. Stronger where the source actually reaches.
  float fine = valueNoise(plane * 22.0);
  float mid = valueNoise(plane * 7.5 + 19.0);
  float broad = valueNoise(plane * 2.4 + 4.0);
  float reveal = smoothstep(0.08, 0.82, V);
  float wobble = (fine - 0.5) * 0.026 + (mid - 0.5) * 0.02;
  float Vsurf = clamp(V + wobble * mix(0.25, 1.0, reveal), 0.0, 1.0);

  vec3 umbra;
  vec3 twilight;
  vec3 lit;
  if (u_light_mode == 1) {
    // Paper wall. The shadow is the dark pole; the sheet stays the light pole.
    umbra = vec3(0.1333, 0.1412, 0.1647);    // #22242A
    twilight = vec3(0.6118, 0.5922, 0.5490); // #9C978C
    lit = vec3(0.9686, 0.9647, 0.9490);      // #F7F6F2
  } else {
    // Dark wall, one large warm source.
    umbra = vec3(0.0510, 0.0549, 0.0667);    // #0D0E11
    twilight = vec3(0.2275, 0.2157, 0.1961); // #3A3732
    lit = vec3(0.9176, 0.9098, 0.8824);      // #EAE8E1
  }

  float cell = max(5.0, u_resolution.x / 420.0);
  float b = bayer8(ivec2(floor(px / cell)));

  vec3 surface;
  if (Vsurf >= 0.34 && Vsurf < 0.44) {
    float t = clamp((Vsurf - 0.34) / 0.10, 0.0, 1.0);
    surface = mix(umbra, twilight, step(b, t));
  } else if (Vsurf >= 0.62 && Vsurf < 0.72) {
    float t = clamp((Vsurf - 0.62) / 0.10, 0.0, 1.0);
    surface = mix(twilight, lit, step(b, t));
  } else if (Vsurf < 0.34) {
    surface = umbra;
  } else if (Vsurf < 0.62) {
    surface = twilight;
  } else {
    surface = lit;
  }

  float tooth = (fine - 0.5) * mix(0.015, 0.07, reveal);
  float undulation = (broad - 0.5) * mix(0.025, 0.11, reveal);
  // Cooler in the umbra, warmer where the disc is visible. Not a second hue.
  vec3 temp = mix(vec3(0.96, 0.98, 1.03), vec3(1.03, 1.005, 0.96), reveal);
  surface *= temp * (1.0 + tooth + undulation);
  float grain = hash(px + vec2(0.17, 0.41)) - 0.5;
  surface += grain * 0.012;

  // One contour: rising Dark → Twilight release. Width tracks a couple of pixels.
  float fw = max(fwidth(Vsurf), 1.0 / u_resolution.y);
  float core = 1.0 - smoothstep(fw * 0.15, fw * 1.55, abs(Vsurf - 0.44));
  vec3 outCol = mix(surface, AMBER, core);

  fragColor = vec4(outCol, 1.0);
}
