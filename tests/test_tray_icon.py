from fancontrol import tray


def test_ink_bbox():
    assert tray.ink_bbox(bytes(25), 5) is None
    m = bytearray(25)
    m[2 * 5 + 1], m[3 * 5 + 3] = 200, 10
    assert tray.ink_bbox(bytes(m), 5) == (1, 2, 4, 4)


def test_compose_centers_glyphs_with_alpha():
    m = bytearray(100)
    m[0] = 255                                       # 1×1 的墨水在 (0,0)
    px = tray.compose_icon_pixels(bytes(m), 10, 4, (0, 0, 1, 1), (1, 2, 3))
    i = (1 * 4 + 1) * 4                              # 置中到 (1,1)
    assert tuple(px[i:i + 4]) == (3, 2, 1, 255) and px.count(0) == len(px) - 4


def test_fit_reference_and_colors():
    assert tray.fit_reference("45") == "88" and tray.fit_reference("--") == "88"
    assert tray.tray_text_rgb("#d29922", light=True) == (0x9A, 0x67, 0x00)
    assert tray.tray_text_rgb("#d29922", light=False) == (0xD2, 0x99, 0x22)
