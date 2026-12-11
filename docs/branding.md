# Branding

Only one piece of Onebook branding is on the station today: the logo on the login screen. This
page says where it lives, how to change it and where more branding is planned.

## Where branding lives today

| Item | Location |
|---|---|
| Logo image | `src/packstation/ui/assets/onebook-logo.png` |
| Code that shows it | `src/packstation/ui/login.py`: `LOGO_PATH`, `LOGO_HEIGHT` and `make_logo_label()` |
| Packaging | `pyproject.toml` ships `assets/*.png` with the `packstation.ui` package |

The logo is drawn on a white rounded plate, because the mark is blue and the login screen is
dark. The plate colour and padding are in the style sheet inside `make_logo_label()`
(`background:#ffffff; border-radius:6px; padding:3px 8px`).

If the file is missing or cannot be read, the logo is simply hidden. Branding never stops a login.

## Change the logo

1. Replace `src/packstation/ui/assets/onebook-logo.png` with the new PNG. Keep the same file
   name, or change `LOGO_PATH` in `login.py`. A wide logo with a transparent background works best.
2. Adjust `LOGO_HEIGHT` (pixels, now 30) in `login.py`. The image is scaled to that height and the
   width follows. Test on the real 800x480 screen: the login screen has little spare height.
3. Adjust the plate colour in the style sheet if the new logo is not blue (for example a white
   logo needs a dark plate, or no plate at all).
4. Run the tests (`.venv/bin/pytest -q tests/test_ui_login.py`).
5. Put the change on the Pi. The Pi runs an installed copy, so a change in the repository does
   nothing until it is copied over. See "Updating a Pi" in [operations.md](operations.md). Restart
   `packstation-ui.service` afterwards.

Do not use a file with unclear usage rights. The logo file is the customer's supplier's (Onebook)
brand asset.

## Planned places (not built)

| Place | Status |
|---|---|
| Top bar of the counter screen | Planned. Not in the code. |
| Splash screen while the app starts | Planned. Not in the code. |
| Printed label | Planned. Today the label has the item, quantity, weight, carton code and QR code only. Space on a 50x25 mm label is tight, so a logo there needs a layout decision first. |
| ERPNext side (desk workspace, icon, print formats) | Done or planned in the other repo, OneBook-ERP/ob-packstation, not here. |
