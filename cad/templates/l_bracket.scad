// Archetype: l_bracket | Z-up | zero external deps
dim_width     = 60;
dim_leg_x     = 50;
dim_leg_z     = 50;
dim_thick     = 4.0;
tol_fit       = 0.15;
hole_d        = 5.2;
$fn = 36;

difference() {
    union() {
        translate([-dim_width/2, 0, 0]) cube([dim_width, dim_leg_x, dim_thick]);
        translate([-dim_width/2, 0, 0]) cube([dim_width, dim_thick, dim_leg_z]);
    }
    for (x = [-dim_width/4, dim_width/4]) {
        translate([x, dim_leg_x*0.65, -1]) cylinder(d = hole_d + tol_fit, h = dim_thick + 2);
        translate([x, -1, dim_leg_z*0.65]) rotate([-90, 0, 0]) cylinder(d = hole_d + tol_fit, h = dim_thick + 2);
    }
}
