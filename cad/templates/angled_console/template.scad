// Archetype: angled_console | Z-up | zero external deps
dim_width      = 180;
dim_depth      = 120;
dim_front_h    = 32;
dim_rear_h     = 95;
dim_wall       = 3.2;
tol_fit        = 0.15;
$fn = 36;

module wedge_shell(w, d, fh, rh) {
    rotate([90, 0, 90])
        linear_extrude(height = w, center = true)
            polygon([[0, 0], [d, 0], [d, rh], [0, fh]]);
}

difference() {
    wedge_shell(dim_width, dim_depth, dim_front_h, dim_rear_h);
    translate([0, dim_wall, dim_wall])
        wedge_shell(dim_width - 2*dim_wall, dim_depth - 2*dim_wall, dim_front_h, dim_rear_h);
}
