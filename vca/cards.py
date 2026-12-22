"""Lo que se ve en Telegram y en GitHub: tarjetas, botones y descripción del PR. Solo texto, sin efectos."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from . import drafts
from .telegram import esc
from .util import fmt_num, plural

Buttons = List[List[Tuple[str, str]]]

KIND_LABEL = {"new": "Artículo nuevo", "improve": "Mejora de un artículo"}
INTENT_LABEL = {
    "informational": "informativa",
    "commercial": "comercial",
    "comparison": "comparación",
    "local": "local",
}
STATUS_LABEL = {
    "proposed": "por decidir", "approved": "en cola", "drafting": "redactando", "review": "borrador por revisar",
    "publishing": "publicándose", "merged": "fusionado, falta desplegar", "live": "en producción, en medición",
    "measured": "medido", "rejected": "descartado", "discarded": "borrador descartado", "expired": "caducado",
    "failed": "con error",
}
STATUS_PLURAL = {
    "review": "borradores por revisar", "merged": "fusionados, falta desplegar", "measured": "medidos",
    "rejected": "descartados", "discarded": "borradores descartados", "expired": "caducados",
}


def status_count(status: str, count: int) -> str:
    return plural(count, STATUS_LABEL[status], STATUS_PLURAL.get(status, STATUS_LABEL[status]))


# --- Botones ----------------------------------------------------------------------


def draft_version(draft: Optional[Mapping[str, Any]]) -> str:
    """Huella corta del borrador: el «Publicar» de un borrador anterior no publica el que lo sustituye."""
    raw = json.dumps(draft or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def proposal_buttons(pid: int) -> Buttons:
    return [[("✍️ Redactar", f"draft:{pid}"), ("💬 Ajustar", f"adjust:{pid}")], [("🗑 Descartar", f"reject:{pid}")]]


def review_buttons(p: Mapping[str, Any]) -> Buttons:
    pid = p["id"]
    return [
        [("🚀 Publicar", f"publish:{pid}:{draft_version(p.get('draft'))}"), ("✏️ Pedir cambios", f"changes:{pid}")],
        [("🗑 Descartar", f"discard:{pid}")],
    ]


def retry_buttons(p: Mapping[str, Any]) -> Buttons:
    pid = p["id"]
    first = [("🔁 Reintentar", f"retry:{pid}")]
    if p.get("draft"):
        first.append(("✏️ Pedir cambios", f"changes:{pid}"))
    return [first, [("🗑 Descartar", f"discard:{pid}")]]


def stop_button(p: Mapping[str, Any]) -> Buttons:
    return [[("✋ No lo publiques", f"stop:{p['id']}")]]


# --- Propuesta ----------------------------------------------------------------------


def metric_line(kw: Optional[Mapping[str, Any]]) -> str:
    if not kw:
        return "sin datos de búsqueda"
    parts = []
    if kw.get("impressions"):
        pos = f" · pos. {fmt_num(kw['position'], 1)}" if kw.get("position") else ""
        parts.append(f"GSC 90 días: {fmt_num(kw['impressions'])} impr. · {plural(kw.get('clicks') or 0, 'clic', 'clics')}{pos}")
    if kw.get("suggest_hits"):
        parts.append(f"autocompletado: {plural(kw['suggest_hits'], 'vez', 'veces')}")
    return " · ".join(parts) or "sin datos de búsqueda"


def proposal_card(p: Mapping[str, Any], kw: Optional[Mapping[str, Any]], url: str) -> str:
    lines = [f"<b>{KIND_LABEL[p['kind']]}</b> · {esc(p['category'])}", f"<b>{esc(p['title'])}</b>"]
    if p["kind"] == "improve":
        lines.append(f"📄 {esc(url)}")
    lines += [
        f"🎯 <i>{esc(p['target_keyword'])}</i> · intención {esc(INTENT_LABEL.get(p['intent'], p['intent']))}",
        f"📊 {esc(metric_line(kw))}",
        f"💡 {esc(p['angle'])}",
        f"🧩 {esc('; '.join(p.get('outline') or []))}",
        f"Por qué: {esc(p['rationale'])}",
    ]
    if p.get("service"):
        lines.append(f"🔗 Servicio: {esc(p['service'])}")
    lines += [f"⚠️ {esc(note)}" for note in p.get("notes") or []]
    lines.append(f"Puntuación: {fmt_num(p['predicted'] or 0, 2)}")
    return "\n".join(lines)


# --- Borrador -------------------------------------------------------------------------


def pr_link(p: Mapping[str, Any]) -> str:
    return f'<a href="{esc(p["pr_url"])}">PR #{p["pr_number"]}</a>'


def own_version_card(p: Mapping[str, Any]) -> str:
    """Cuando el PR lleva cambios hechos a mano: enseñar el borrador confundiría, porque no es lo que se publica."""
    return "\n".join([
        f"📝 <b>El PR lleva tu versión</b> · {KIND_LABEL[p['kind']]}",
        f"<b>{esc(p['title'])}</b>",
        "Has cambiado el artículo en el PR, así que se publica lo que hay ahí y no mi borrador. Si quieres que siga yo, "
        "pulsa «✏️ Pedir cambios» y parto de tu texto.",
        f"{pr_link(p)} (CI en marcha)",
    ])


def publishing_card(p: Mapping[str, Any]) -> str:
    step = f"espero a que CI pase para fusionar: {pr_link(p)}" if p.get("publishing_since") else "pongo la rama al día"
    return f"⏳ «{esc(p['title'])}» se está publicando: {step}"


def review_card(p: Mapping[str, Any], own: Sequence[str] = (), dry_run: bool = False) -> str:
    if p.get("manual"):
        return own_version_card(p)
    d = p["draft"]
    links = drafts.external_links(d)
    changes = d.get("changes") or []
    lines = [
        f"📝 <b>Borrador listo</b> · {KIND_LABEL[p['kind']]}",
        f"<b>{esc(d['headline'])}</b>",
        *(f"{name}: {esc(value)}" for name, value in drafts.metadata(d, own)),
        f"{fmt_num(drafts.draft_words(d))} palabras · {esc(d['reading'])} · {esc(d['category'])}",
        f"🎯 {esc(p['target_keyword'])}",
        f"🌐 Enlaces externos: {esc(', '.join(links))}" if links else "🌐 Sin enlaces externos",
    ]
    if p.get("pr_url"):
        lines.append(f"{pr_link(p)} (CI en marcha)")
    elif dry_run:
        lines.append("Modo de prueba: no he subido la rama ni abierto PR.")
    if changes:
        lines.append("🔍 <b>Qué cambia</b>")
        lines += [f"• {esc(change)}" for change in changes]
    if p.get("notes"):
        lines.append("👀 <b>Míralo antes de publicar</b>")
        lines += [f"• {esc(note)}" for note in p["notes"]]
    if d.get("needs_input"):
        lines.append("⚠️ <b>Necesito que me confirmes:</b>")
        lines += [f"• {esc(question)}" for question in d["needs_input"]]
        lines.append("Respóndeme con «✏️ Pedir cambios».")
    return "\n".join(lines)


# --- GitHub ------------------------------------------------------------------------------


def no_mentions(text: str) -> str:
    """Evita que un texto de la IA avise a usuarios de GitHub (@usuario) o cierre incidencias («fixes #3», «fixes GH-3»)."""
    return re.sub(r"@|#(?=\d)|\bGH-(?=\d)", lambda m: m.group(0) + "\u2060", text, flags=re.I)


def commit_title(p: Mapping[str, Any]) -> str:
    title = f"nuevo artículo «{p['draft']['headline']}»" if p["kind"] == "new" else f"mejora de {p['slug']}"
    return "blog: " + no_mentions(title)


def merge_title(p: Mapping[str, Any], branch: str, method: str) -> str:
    return no_mentions(f"Merge {branch}: {p['draft']['headline']}") if method == "merge" else commit_title(p)


def pr_body(p: Mapping[str, Any], own: Sequence[str] = ()) -> str:
    draft = p["draft"]
    lines = [
        f"**{KIND_LABEL[p['kind']]}** propuesto por vertice-content-agent.",
        "",
        f"- Palabra clave: {p['target_keyword']} (intención {INTENT_LABEL.get(p['intent'], p['intent'])})",
        f"- Por qué: {p['rationale']}",
        *(f"- {name}: {value}" for name, value in drafts.metadata(draft, own)),
        f"- Lectura: {draft['reading']}",
    ]
    links = drafts.external_links(draft)
    if links:
        lines.append(f"- Enlaces externos: {', '.join(links)}")
    if p.get("notes"):
        lines += ["", "**Para revisar:**"] + [f"- {note}" for note in p["notes"]]
    if draft.get("needs_input"):
        lines += ["", "**Pendiente de confirmar:**"] + [f"- {question}" for question in draft["needs_input"]]
    lines += ["", "Se fusiona desde Telegram cuando lo apruebas y CI está en verde. Si corriges el artículo en esta "
              "rama, el agente conserva tus cambios al publicarlo."]
    return no_mentions("\n".join(lines))
