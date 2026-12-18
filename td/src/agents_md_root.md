# ESOP - Easy Splat Operators (prototype)

Open TouchDesigner operator family for 3D Gaussian Splatting.

- `esop_splat_in`     : file (.ply INRIA / .spz) -> ESOP canonical POP (P, Color, Scale, Orient(x,y,z,w), Sh vec3[K])
- `esop_splat_render` : canonical POP + Camera -> premultiplied RGBA TOP (+ optional depth)

Demo: esop_splat_in -> esop_splat_render -> splat_out (null TOP), camera `cam_orbit` orbiting `cam_target`
(Demo page on this COMP: Orbit, Orbitspeed, Orbitradius, Orbitheight, Orbitangle; the orbit angle is
integrated by orbit_rate -> orbit_speed -> orbit_angle, so it only advances while the timeline plays).
Each operator carries its own agents_md.
