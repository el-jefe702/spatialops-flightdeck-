// Archetype: flat_panel | Z-up | laser/CNC ready
dim_width   = 200;
dim_height  = 120;
dim_thick   = 3.175;
dim_kerf    = 0.12;
tol_fit     = 0.12;
hole_d      = 3.4;
$fn = 36;

linear_extrude(height = dim_thick)
difference() {
    offset(r = 3) offset(delta = -3) square([dim_width, dim_height], center = true);
    for (x = [-dim_width/2 + 10, dim_width/2 - 10], y = [-dim_height/2 + 10, dim_height/2 - 10])
        translate([x, y]) circle(d = hole_d + tol_fit);
}
