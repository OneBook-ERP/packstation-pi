from packstation.printing.label import LabelContent, label_lines

LEFT_MARGIN = 60
LINE_SPACING = 70
FIRST_LINE_Y = 80
QR_Y = 460


def tspl_text(x: int, y: int, text: str, scale: int = 2) -> str:
    """One TSPL text command in the built-in font."""
    return f'TEXT {x},{y},"3",0,{scale},{scale},"{text}"'


def render_tspl(content: LabelContent) -> bytes:
    """TSPL program for a 4x6 inch label at 203 DPI."""
    commands = ["SIZE 4,6", "GAP 0,0", "DIRECTION 0", "CLS"]
    for index, line in enumerate(label_lines(content)):
        commands.append(tspl_text(LEFT_MARGIN, FIRST_LINE_Y + index * LINE_SPACING, line))
    commands.append(f'QRCODE {LEFT_MARGIN},{QR_Y},L,8,A,0,M2,S7,"{content.carton_code}"')
    commands.append(tspl_text(LEFT_MARGIN, QR_Y + 380, content.carton_code))
    if content.is_partial:
        commands.append(tspl_text(LEFT_MARGIN, QR_Y + 480, "PARTIAL", scale=4))
    commands.append("PRINT 1")
    return ("\r\n".join(commands) + "\r\n").encode("ascii", errors="replace")
