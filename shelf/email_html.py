"""A branded HTML version of our plain-text emails. The text version is still sent alongside it."""
import html
import re

_URL = re.compile(r"https?://[^\s<>\"]+")
BLUE, INK, MUTED, LINE, PAGE, RED = "#1F66E0", "#18212F", "#5b6676", "#e4dfd0", "#f6f4ee", "#B3261E"


def _link(match: re.Match) -> str:
    url = match.group(0).rstrip(".,);")
    tail = match.group(0)[len(url):]
    return f'<a href="{url}" style="color:{BLUE}">{url}</a>{tail}'


def _code_block(code: str, button: tuple[str, str] | None) -> str:
    out = ""
    if button:
        out += (f'<p style="margin:4px 0 14px"><a href="{html.escape(button[1], quote=True)}" style="display:inline-block;'
                f'background:{BLUE};color:#ffffff;text-decoration:none;font-weight:600;font-size:15px;padding:12px 22px;'
                f'border-radius:8px">{html.escape(button[0])}</a></p>'
                f'<p style="margin:0 0 8px;font-size:13px;color:{MUTED}">Or copy this code (tap it once to select it all):</p>')
    return out + (f'<div style="margin:0 0 18px;padding:14px 16px;background:{PAGE};border:1px dashed {LINE};border-radius:8px;'
                  f'font-family:ui-monospace,Consolas,Menlo,monospace;font-size:16px;color:{INK};word-break:break-all;'
                  f'-webkit-user-select:all;user-select:all">{html.escape(code)}</div>')


def _paragraph(block: str) -> str:
    lines, parts, buttons = block.split("\n"), [], []
    for line in lines:
        if _URL.fullmatch(line.strip()):
            buttons.append(line.strip())
        else:
            parts.append(re.sub(r"https?://[^\s<>\"&]+", _link, html.escape(line)))
    out = f'<p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:{INK}">{"<br>".join(parts)}</p>' if parts else ""
    for url in buttons:
        safe = html.escape(url, quote=True)
        out += (f'<p style="margin:4px 0 20px"><a href="{safe}" style="display:inline-block;background:{BLUE};color:#ffffff;'
                f'text-decoration:none;font-weight:600;font-size:15px;padding:12px 22px;border-radius:8px">Open in Circuit11 AI</a></p>')
    return out


def render_html(subject: str, text: str, code: str | None = None, button: tuple[str, str] | None = None) -> str:
    emergency = subject.upper().startswith("EMERGENCY")
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    body = "".join(_code_block(code, button) if code and b.strip() == code else _paragraph(b) for b in blocks)
    banner = (f'<div style="background:{RED};color:#ffffff;font-weight:700;font-size:14px;padding:10px 28px;'
              f'letter-spacing:.02em">EMERGENCY: call this customer now</div>') if emergency else ""
    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:{PAGE}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PAGE};padding:28px 12px">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;border:1px solid {LINE};border-radius:12px;overflow:hidden;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif">
<tr><td style="background:{BLUE};padding:18px 28px;color:#ffffff;font-size:20px;font-weight:700;letter-spacing:-.01em">DeskFly<span style="font-weight:400">AI</span></td></tr>
<tr><td>{banner}</td></tr>
<tr><td style="padding:26px 28px 10px">
<h1 style="margin:0 0 18px;font-size:20px;line-height:1.3;color:{INK}">{html.escape(subject)}</h1>
{body}
</td></tr>
<tr><td style="padding:16px 28px 22px;border-top:1px solid {LINE};font-size:12px;line-height:1.5;color:{MUTED}">Circuit11 AI answers your customers after hours and sends you the job details. Wichita, Kansas.</td></tr>
</table>
</td></tr></table>
</body></html>"""
