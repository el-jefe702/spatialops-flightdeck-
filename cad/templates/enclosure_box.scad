// Archetype: enclosure_box | Z-up | zero external deps
dim_length = 150;
dim_width  = 110;
dim_height = 38;
dim_wall   = 3.0;
dim_corner_r = 6;
tol_fit    = 0.15;
mount_d    = 3.4;
$fn = 48;

module rounded_box(l, w, h, r) {
    hull() {
        for (x = [-l/2 + r, l/2 - r], y = [-w/2 + r, w/2 - r])
            translate([x, y, 0]) cylinder(r = r, h = h);
    }
}

difference() {
    rounded_box(dim_length, dim_width, dim_height, dim_corner_r);
    translate([0, 0, dim_wall])
        rounded_box(dim_length - 2*dim_wall, dim_width - 2*dim_wall, dim_height, max(1, dim_corner_r - dim_wall));
    for (x = [-dim_length/2 + 8, dim_length/2 - 8], y = [-dim_width/2 + 8, dim_width/2 - 8])
        translate([x, y, -1]) cylinder(d = mount_d + tol_fit, h = dim_wall + 2);
}
