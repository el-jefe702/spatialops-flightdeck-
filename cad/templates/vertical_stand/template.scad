// Archetype: vertical_stand | Z-up | slot-fit stand/hub
dim_height      = 240;
dim_base_d      = 130;
dim_stock_t     = 3.175;
dim_base_t      = 6.0;
dim_kerf        = 0.12;
tol_fit         = 0.12;
slot_w          = dim_stock_t - dim_kerf;
$fn = 64;

module base_disk() {
    difference() {
        cylinder(d = dim_base_d, h = dim_base_t);
        cube([48, slot_w + tol_fit, dim_base_t * 3], center = true);
        rotate([0, 0, 90]) cube([48, slot_w + tol_fit, dim_base_t * 3], center = true);
    }
}

color([0.0, 0.95, 1.0]) base_disk();
color([0.82, 0.19, 0.94])
    translate([0, -dim_stock_t/2, dim_base_t])
        rotate([90, 0, 0])
            linear_extrude(dim_stock_t)
                polygon([[-26, 0], [26, 0], [9, dim_height], [-9, dim_height]]);
