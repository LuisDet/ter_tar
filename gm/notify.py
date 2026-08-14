"""Notificaciones por correo (SMTP multipart o HTTP).

Tipos:
  conflict — solo autor; lista de objetos en conflicto
  deploy   — autor; si prod → + coordinador de área + gerentes (always)
"""

from __future__ import annotations

import base64
import html
import json
import smtplib
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from .config import Config, EmailConfig
from .core import say
from .git import PrInfo


@dataclass
class NotifyObject:
    """Fila de objeto en el correo (conflicto o deploy)."""
    name: str
    path: str = ""
    detail: str = ""  # versión, tipo Oracle, error, etc.


@dataclass
class NotifyContext:
    kind: str = "deploy"  # deploy | conflict
    env_name: str = ""
    branch: str = ""
    source_label: str = ""
    ref: str = ""
    schema: str = ""
    success: bool = True
    error: str = ""
    log_path: Path | None = None
    pr_info: PrInfo | None = None
    commit_author: str = ""
    commit_email: str = ""
    ticket: str = ""
    prod: bool = False
    source_branch: str = ""  # rama del ticket / PR
    vs_branch: str = ""  # contra qué (Master, Developer…)
    objects: list[NotifyObject] = field(default_factory=list)


def _norm_key(value: str) -> str:
    return value.strip().lower()


def _author_keys(ctx: NotifyContext) -> tuple[str, list[str]]:
    """(email_principal, claves para mapear área)."""
    author_email = ""
    keys: list[str] = []
    if ctx.pr_info and ctx.pr_info.author_email:
        author_email = ctx.pr_info.author_email
        keys.append(ctx.pr_info.author_email)
        if ctx.pr_info.author_name:
            keys.append(ctx.pr_info.author_name)
    elif ctx.commit_email:
        author_email = ctx.commit_email
        keys.append(ctx.commit_email)
        if ctx.commit_author:
            keys.append(ctx.commit_author)
    return author_email, keys


def resolve_recipients(cfg: Config, ctx: NotifyContext) -> list[str]:
    """
    conflict → solo autor.
    deploy prod → autor + always + coordinador de área.
    deploy no-prod → autor + always (sin coordinador de área).
    """
    email_cfg = cfg.email
    out: list[str] = []
    seen: set[str] = set()

    def add(addr: str) -> None:
        a = addr.strip()
        if not a or "@" not in a:
            return
        k = _norm_key(a)
        if k not in seen:
            seen.add(k)
            out.append(a)

    author_email, author_keys = _author_keys(ctx)
    if author_email:
        add(author_email)

    if (ctx.kind or "deploy").lower() == "conflict":
        return out

    # gerentes siempre en deploy
    for addr in email_cfg.coordinators_always:
        add(addr)

    if not ctx.prod:
        return out

    # producción: coordinador del área del autor
    author_norms = {_norm_key(k) for k in author_keys if k}
    for area in email_cfg.areas.values():
        area_authors = {_norm_key(a) for a in area.authors if a}
        if author_norms & area_authors:
            add(area.coordinator)

    by_author = email_cfg.coordinators_by_author
    norm_map = {_norm_key(k): v for k, v in by_author.items()}
    for key in author_keys:
        coord = by_author.get(key) or norm_map.get(_norm_key(key))
        if coord:
            add(coord)

    return out


def build_subject(ctx: NotifyContext) -> str:
    if (ctx.kind or "deploy").lower() == "conflict":
        ticket = ctx.ticket or "?"
        vs = ctx.vs_branch or "Master"
        src = ctx.source_branch or ctx.branch or "?"
        return f"[Git Manager] Conflicto — {src} vs {vs} ({ticket})"
    status = "OK" if ctx.success else "ERROR"
    env = ctx.env_name or "?"
    tag = "PROD " if ctx.prod else ""
    ticket = f" — {ctx.ticket}" if ctx.ticket else ""
    return f"[Git Manager] {tag}Deploy {env} {status}{ticket} — {ctx.source_label}"


def build_plain_body(ctx: NotifyContext) -> str:
    if (ctx.kind or "deploy").lower() == "conflict":
        return _plain_conflict(ctx)
    return _plain_deploy(ctx)


def build_html_body(ctx: NotifyContext) -> str:
    if (ctx.kind or "deploy").lower() == "conflict":
        return _html_conflict(ctx)
    return _html_deploy(ctx)


def _esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def _plain_conflict(ctx: NotifyContext) -> str:
    src = ctx.source_branch or ctx.branch or "?"
    vs = ctx.vs_branch or "Master"
    lines = [
        "Git Manager — CONFLICTO DE OBJETOS",
        "",
        f"Se intentó integrar la rama '{src}' contra '{vs}'.",
        f"Ticket: {ctx.ticket or '-'}",
        f"Autor: {ctx.commit_author} <{ctx.commit_email}>",
        "",
        "Objetos en conflicto:",
    ]
    if not ctx.objects:
        lines.append("  (sin detalle)")
    else:
        for o in ctx.objects:
            extra = f" — {o.detail}" if o.detail else ""
            path = f"  [{o.path}]" if o.path else ""
            lines.append(f"  - {o.name}{extra}{path}")
    lines.extend([
        "",
        "Acción sugerida: ready-master (rebase sobre Master actualizado)",
        "o coordinar con el dueño del objeto si la otra rama aún no llegó a Master.",
        "",
        "Nota: este aviso se envía solo al autor (no al coordinador).",
    ])
    return "\n".join(lines)


def _plain_deploy(ctx: NotifyContext) -> str:
    status = "EXITOSO" if ctx.success else "FALLIDO"
    where = "producción" if ctx.prod else (ctx.env_name or "ambiente")
    lines = [
        f"Git Manager — DESPLIEGUE {status}",
        "",
    ]
    if ctx.success and ctx.prod:
        lines.append(f"Se compiló correctamente en la base de datos de {where}.")
    elif ctx.success:
        lines.append(f"Despliegue OK en {where}.")
    else:
        lines.append(f"El despliegue en {where} FALLÓ.")
    lines.extend([
        "",
        f"Ambiente: {ctx.env_name}",
        f"Producción: {'sí' if ctx.prod else 'no'}",
        f"Ticket: {ctx.ticket or '-'}",
        f"Rama destino: {ctx.branch}",
        f"Fuente: {ctx.source_label}",
        f"Commit Git (SHA): {ctx.ref}",
        f"Esquema Oracle: {ctx.schema}",
    ])
    if ctx.pr_info:
        lines.extend([
            "",
            f"PR #{ctx.pr_info.number}: {ctx.pr_info.title}",
            f"Rama origen: {ctx.pr_info.source_branch}",
            f"Autor: {ctx.pr_info.author_name} <{ctx.pr_info.author_email}>",
        ])
    elif ctx.commit_author or ctx.commit_email:
        lines.extend(["", f"Autor: {ctx.commit_author} <{ctx.commit_email}>"])
    if ctx.objects:
        lines.extend(["", "Objetos:"])
        for o in ctx.objects:
            extra = f" — {o.detail}" if o.detail else ""
            lines.append(f"  - {o.name}{extra}")
    if not ctx.success and ctx.error:
        lines.extend(["", "Error:", ctx.error])
    if ctx.log_path:
        lines.extend(["", f"Log: {ctx.log_path.name}"])
    return "\n".join(lines)


def _html_shell(title: str, badge: str, badge_color: str, inner: str) -> str:
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{_esc(title)}</title></head>
<body style="margin:0;padding:0;background:#f4f4f4;font-family:Segoe UI,Arial,sans-serif;color:#222">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f4f4f4;padding:24px 12px">
<tr><td align="center">
<table role="presentation" width="600" cellspacing="0" cellpadding="0" style="background:#ffffff;border:1px solid #e0e0e0;border-radius:6px">
<tr><td style="padding:16px 20px;border-bottom:1px solid #eee">
  <span style="display:inline-block;padding:4px 10px;border-radius:4px;background:{badge_color};color:#fff;font-size:12px;font-weight:700">{_esc(badge)}</span>
  <div style="margin-top:10px;font-size:18px;font-weight:600">{_esc(title)}</div>
</td></tr>
<tr><td style="padding:20px">{inner}</td></tr>
<tr><td style="padding:12px 20px;border-top:1px solid #eee;font-size:12px;color:#888">Git Manager</td></tr>
</table>
</td></tr></table>
</body></html>"""


def _html_kv(rows: list[tuple[str, str]]) -> str:
    cells = "".join(
        f'<tr><td style="padding:4px 8px 4px 0;color:#666;vertical-align:top">{_esc(k)}</td>'
        f'<td style="padding:4px 0;font-weight:600">{_esc(v)}</td></tr>'
        for k, v in rows if v
    )
    return f'<table role="presentation" cellspacing="0" cellpadding="0" style="font-size:14px">{cells}</table>'


def _html_obj_table(headers: list[str], rows: list[list[str]]) -> str:
    th = "".join(
        f'<th style="text-align:left;padding:8px;border-bottom:2px solid #ddd;font-size:12px;color:#555">{_esc(h)}</th>'
        for h in headers
    )
    body = ""
    for row in rows:
        tds = "".join(
            f'<td style="padding:8px;border-bottom:1px solid #eee;font-size:13px;font-family:Consolas,monospace">{_esc(c)}</td>'
            for c in row
        )
        body += f"<tr>{tds}</tr>"
    return (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        f'style="border-collapse:collapse;margin-top:8px"><tr>{th}</tr>{body}</table>'
    )


def _html_conflict(ctx: NotifyContext) -> str:
    src = ctx.source_branch or ctx.branch or "?"
    vs = ctx.vs_branch or "Master"
    intro = (
        f"<p style=\"margin:0 0 12px;font-size:14px;line-height:1.5\">"
        f"Se intentó integrar la rama <b>{_esc(src)}</b> contra <b>{_esc(vs)}</b>.</p>"
    )
    meta = _html_kv([
        ("Ticket", ctx.ticket or "-"),
        ("Autor", f"{ctx.commit_author} <{ctx.commit_email}>".strip()),
        ("Objetos", str(len(ctx.objects))),
    ])
    if ctx.objects:
        table = _html_obj_table(
            ["Objeto", "Detalle", "Path"],
            [[o.name, o.detail, o.path] for o in ctx.objects],
        )
    else:
        table = "<p style=\"color:#888\">(sin detalle de objetos)</p>"
    note = (
        "<p style=\"margin:16px 0 0;font-size:13px;color:#666\">"
        "Acción sugerida: <b>ready-master</b> sobre Master actualizado. "
        "Este aviso se envía <b>solo al autor</b>.</p>"
    )
    return _html_shell(
        "Conflicto de objetos",
        "CONFLICTO",
        "#c47a2c",
        intro + meta + "<div style=\"margin-top:16px\"><b>Objetos en conflicto</b>" + table + "</div>" + note,
    )


def _html_deploy(ctx: NotifyContext) -> str:
    where = "producción" if ctx.prod else (ctx.env_name or "ambiente")
    if ctx.success:
        badge, color = ("COMPILADO", "#2f7d4a") if ctx.prod else ("OK", "#2f7d4a")
        title = f"Se compiló en la base de datos de {where}" if ctx.prod else f"Despliegue OK — {where}"
        intro = f"<p style=\"margin:0 0 12px;font-size:14px\">Ticket <b>{_esc(ctx.ticket or '-')}</b> desplegado correctamente.</p>"
    else:
        badge, color = "FALLÓ", "#b33a3a"
        title = f"Despliegue fallido en {where}"
        intro = f"<p style=\"margin:0 0 12px;font-size:14px;color:#b33a3a\">No se completó el compile.</p>"

    meta_rows = [
        ("Ambiente", ctx.env_name),
        ("Producción", "sí" if ctx.prod else "no"),
        ("Ticket", ctx.ticket or "-"),
        ("Rama", ctx.branch),
        ("Fuente", ctx.source_label),
        ("Commit Git (SHA)", ctx.ref),
        ("Esquema", ctx.schema),
    ]
    if ctx.pr_info:
        meta_rows.append(("PR", f"#{ctx.pr_info.number} {ctx.pr_info.title}"))
        meta_rows.append(("Autor", f"{ctx.pr_info.author_name} <{ctx.pr_info.author_email}>"))
    elif ctx.commit_author or ctx.commit_email:
        meta_rows.append(("Autor", f"{ctx.commit_author} <{ctx.commit_email}>"))

    parts = [intro, _html_kv(meta_rows)]
    if ctx.objects:
        parts.append("<div style=\"margin-top:16px\"><b>Objetos</b>")
        parts.append(_html_obj_table(
            ["Objeto", "Detalle", "Path"],
            [[o.name, o.detail, o.path] for o in ctx.objects],
        ))
        parts.append("</div>")
    if not ctx.success and ctx.error:
        parts.append(
            f"<div style=\"margin-top:16px;padding:10px;background:#fdecec;border-radius:4px\">"
            f"<b>Error</b><pre style=\"margin:8px 0 0;white-space:pre-wrap;font-size:12px\">{_esc(ctx.error)}</pre></div>"
        )
    if ctx.log_path:
        parts.append(f"<p style=\"margin-top:12px;font-size:12px;color:#888\">Log: {_esc(ctx.log_path.name)}</p>")
    return _html_shell(title, badge, color, "".join(parts))


# compat tests viejos
def _build_body(ctx: NotifyContext) -> str:
    return build_plain_body(ctx)


def build_http_payload(
    email_cfg: EmailConfig,
    ctx: NotifyContext,
    recipients: list[str],
    subject: str,
    body: str,
    html_body: str = "",
) -> dict:
    """Payload JSON para el endpoint HTTP (contrato estable)."""
    payload: dict = {
        "from": email_cfg.from_addr,
        "to": recipients,
        "subject": subject,
        "body": body,
        "html_body": html_body or "",
        "kind": ctx.kind,
        "env": ctx.env_name,
        "success": ctx.success,
        "source": ctx.source_label,
        "ref": ctx.ref,
        "ticket": ctx.ticket,
        "prod": ctx.prod,
        "objects": [
            {"name": o.name, "path": o.path, "detail": o.detail}
            for o in ctx.objects
        ],
    }
    if email_cfg.attach_log and ctx.log_path and ctx.log_path.is_file():
        raw = ctx.log_path.read_bytes()
        payload["attachments"] = [{
            "filename": ctx.log_path.name,
            "content_base64": base64.b64encode(raw).decode("ascii"),
            "content_type": "text/plain",
        }]
    return payload


def _smtp_secret(email_cfg: EmailConfig) -> str:
    """App passwords de Google a veces se pegan con espacios."""
    return (email_cfg.password or "").replace(" ", "").strip()


def _send_smtp(
    email_cfg: EmailConfig,
    recipients: list[str],
    subject: str,
    plain: str,
    html_body: str,
    ctx: NotifyContext,
) -> None:
    if not email_cfg.smtp_host or not email_cfg.from_addr:
        say("WARN", "Email SMTP incompleto (smtp_host/from).")
        return

    # multipart/alternative = plain + html; si hay adjunto → mixed envolvente
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(plain, "plain", "utf-8"))
    alt.attach(MIMEText(html_body, "html", "utf-8"))

    attach = email_cfg.attach_log and ctx.log_path and ctx.log_path.is_file()
    if attach:
        msg: MIMEMultipart = MIMEMultipart("mixed")
        msg.attach(alt)
        part = MIMEApplication(ctx.log_path.read_bytes(), Name=ctx.log_path.name)
        part["Content-Disposition"] = f'attachment; filename="{ctx.log_path.name}"'
        msg.attach(part)
    else:
        msg = alt

    msg["From"] = email_cfg.from_addr
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject

    secret = _smtp_secret(email_cfg)
    user = (email_cfg.user or "").strip()

    try:
        if email_cfg.use_tls:
            with smtplib.SMTP(email_cfg.smtp_host, email_cfg.smtp_port, timeout=30) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                if user and secret:
                    smtp.login(user, secret)
                smtp.sendmail(email_cfg.from_addr, recipients, msg.as_string())
        else:
            with smtplib.SMTP(email_cfg.smtp_host, email_cfg.smtp_port, timeout=30) as smtp:
                if user and secret:
                    smtp.login(user, secret)
                smtp.sendmail(email_cfg.from_addr, recipients, msg.as_string())
    except smtplib.SMTPAuthenticationError as e:
        raise RuntimeError(
            "SMTP auth rechazada (535). En Gmail use Contraseña de aplicación "
            "(16 caracteres), no la clave normal. Revise usuario/from y que "
            "smtp_host sea smtp.gmail.com (no smpt)."
        ) from e
    say("OK", f"Email SMTP enviado a: {', '.join(recipients)}")


def _send_http(
    email_cfg: EmailConfig,
    recipients: list[str],
    subject: str,
    plain: str,
    html_body: str,
    ctx: NotifyContext,
) -> None:
    if not email_cfg.endpoint.strip():
        say("WARN", "Email HTTP incompleto (endpoint).")
        return
    if not email_cfg.from_addr.strip():
        say("WARN", "Email HTTP incompleto (from).")
        return

    payload = build_http_payload(email_cfg, ctx, recipients, subject, plain, html_body)
    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if email_cfg.api_token:
        headers["Authorization"] = f"Bearer {email_cfg.api_token}"

    req = urllib.request.Request(
        email_cfg.endpoint.strip(),
        data=data,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        code = getattr(resp, "status", None) or resp.getcode()
        if code >= 400:
            raise urllib.error.HTTPError(email_cfg.endpoint, code, "HTTP error", resp.headers, None)
    say("OK", f"Email HTTP enviado a: {', '.join(recipients)}")


def send_notification(cfg: Config, ctx: NotifyContext) -> bool:
    """Envía correo multipart (plain+html) por SMTP o HTTP. No lanza; True si envió."""
    email_cfg = cfg.email
    if not email_cfg.enabled:
        return False
    if (ctx.kind or "deploy").lower() == "deploy" and email_cfg.on_failure_only and ctx.success:
        return False

    recipients = resolve_recipients(cfg, ctx)
    if not recipients:
        say("WARN", "Email: sin destinatarios (autor/coordinadores).")
        return False

    subject = build_subject(ctx)
    plain = build_plain_body(ctx)
    html_body = build_html_body(ctx)
    provider = (email_cfg.provider or "smtp").lower()

    try:
        if provider == "http":
            _send_http(email_cfg, recipients, subject, plain, html_body, ctx)
        else:
            _send_smtp(email_cfg, recipients, subject, plain, html_body, ctx)
        return True
    except Exception as e:
        say("WARN", f"No se pudo enviar email ({provider}): {e}")
        return False


def send_deploy_notification(cfg: Config, ctx: NotifyContext) -> bool:
    """Alias histórico."""
    if not ctx.kind:
        ctx.kind = "deploy"
    return send_notification(cfg, ctx)
