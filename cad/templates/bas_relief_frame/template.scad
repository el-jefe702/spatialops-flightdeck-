// Archetype: bas_relief_frame | Z-up | recessed plaque/frame
dim_width      = 180;
dim_height     = 140;
dim_depth      = 14;
dim_border     = 14;
dim_recess     = 6;
tol_fit        = 0.15;
$fn = 36;

difference() {
    translate([-dim_width/2, -dim_height/2, 0]) cube([dim_width, dim_height, dim_depth]);
    translate([-(dim_width - 2*dim_border)/2, -(dim_height - 2*dim_border)/2, dim_depth - dim_recess])
        cube([dim_width - 2*dim_border + tol_fit, dim_height - 2*dim_border + tol_fit, dim_recess + 1]);
}
