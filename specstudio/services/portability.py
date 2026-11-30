"""Readable engineering handoff export and backwards-compatible project ZIP import.

The current export endpoint emits Markdown content from project records and immutable document versions only.
The importer continues to accept legacy restore archives with strict size, path, checksum, and schema validation.
"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import stat
import zipfile

from ..config import SCHEMA_VERSION, Settings
from ..core.errors import ApiError, bad, conflict
from ..core.util import UUID_RE, jdump, jload, new_id, now, rows, sha256_hex
from ..db.conn import tx
from . import documents as docs
from . import state
from .events import emit
from .skills_registry import SkillRegistry, read_verified
from .store import FileStore

FORMAT = "specstudio-project-export"
FORMAT_VERSION = 1
MAX_ENTRIES = 20_000
UUID_ANY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# Insert order for import (parents first). Cyclic FKs are DEFERRABLE; the rest follow this order.
TABLES = ["projects", "stages", "conversations", "agent_runs", "messages", "questions", "answers", "project_memory", "decisions",
          "documents", "document_versions", "requirements", "provenance_links", "approvals", "stage_transitions", "focus_contracts",
          "context_index", "project_events"]
# columns whose values are JSON text that may embed ids (remapped on collision)
JSON_COLS = {"stages": ["runtime"], "messages": ["meta"], "agent_runs": ["usage", "context_manifest", "validation"],
             "document_versions": ["validation"], "focus_contracts": ["contract"], "project_events": ["payload"]}
STAGE_DIR = docs.STAGE_DIRS
STAGE_TITLES = {
    "interview": "Interview Me — المقابلة",
    "idea-refine": "Idea Refine — تحسين الفكرة",
    "spec": "Spec-Driven Development — المواصفات الهندسية",
    "planning": "Planning and Task Breakdown — التخطيط",
}


def export_handoff(conn, store: FileStore, project_id: str) -> bytes:
    """Build a user-facing engineering handoff from persisted project content only.

    This intentionally omits the relational restore dump and all pinned skill files. The
    legacy importer below still accepts archives created by earlier SpecStudio versions.
    """
    project = conn.execute("SELECT id,name,initial_idea,current_stage_id,status,language,created_at,updated_at "
                           "FROM projects WHERE id=?", (project_id,)).fetchone()
    if project is None:
        raise ValueError("project does not exist")
    project = dict(project)
    stages = [dict(r) for r in conn.execute("SELECT * FROM stages WHERE project_id=? ORDER BY ordinal", (project_id,))]
    stage_by_id = {s["id"]: s for s in stages}
    current = stage_by_id.get(project["current_stage_id"])
    progress, stage_progress = state.compute_progress(conn, project_id)
    progress_by_key = {s["stage_key"]: s for s in stage_progress}
    messages = [dict(r) for r in conn.execute(
        "SELECT * FROM messages WHERE project_id=? AND role IN ('user','assistant') ORDER BY stage_id,sequence_number", (project_id,))]
    questions = [dict(r) for r in conn.execute(
        "SELECT * FROM questions WHERE project_id=? ORDER BY stage_id,ordinal,created_at,id", (project_id,))]
    answers = [dict(r) for r in conn.execute(
        "SELECT * FROM answers WHERE project_id=? ORDER BY stage_id,question_id,version", (project_id,))]
    memories = [dict(r) for r in conn.execute(
        "SELECT * FROM project_memory WHERE project_id=? ORDER BY created_at,id", (project_id,))]
    decisions = [dict(r) for r in conn.execute(
        "SELECT * FROM decisions WHERE project_id=? ORDER BY decision_key,version", (project_id,))]
    requirements = [dict(r) for r in conn.execute(
        "SELECT * FROM requirements WHERE project_id=? ORDER BY requirement_type,req_key,version", (project_id,))]
    transitions = [dict(r) for r in conn.execute(
        "SELECT * FROM stage_transitions WHERE project_id=? ORDER BY created_at,id", (project_id,))]
    events = [dict(r) for r in conn.execute(
        "SELECT event_type,entity_type,entity_id,payload,sequence_number,actor,created_at FROM project_events "
        "WHERE project_id=? ORDER BY sequence_number", (project_id,))]
    approvals = [dict(r) for r in conn.execute(
        "SELECT a.approval_status,a.artifact_version,a.approved_at,a.note,d.title,d.file_path,s.stage_key "
        "FROM approvals a JOIN documents d ON d.id=a.artifact_id JOIN stages s ON s.id=a.stage_id "
        "WHERE a.project_id=? ORDER BY a.approved_at,a.id", (project_id,))]
    document_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM documents WHERE project_id=? ORDER BY file_path,id", (project_id,))]
    versions = [dict(r) for r in conn.execute(
        "SELECT * FROM document_versions WHERE project_id=? ORDER BY document_id,version_number", (project_id,))]
    versions_by_doc: dict[str, list[dict]] = {}
    for version in versions:
        versions_by_doc.setdefault(version["document_id"], []).append(version)
    answers_by_question: dict[str, list[dict]] = {}
    for answer in answers:
        answers_by_question.setdefault(answer["question_id"], []).append(answer)
    questions_by_stage: dict[str, list[dict]] = {}
    for question in questions:
        questions_by_stage.setdefault(question["stage_id"], []).append(question)
    messages_by_stage: dict[str, list[dict]] = {}
    for message in messages:
        messages_by_stage.setdefault(message["stage_id"], []).append(message)
    memory_by_stage: dict[str | None, list[dict]] = {}
    for item in memories:
        memory_by_stage.setdefault(item["stage_id"], []).append(item)

    files: dict[str, bytes] = {}

    def put(path: str, body: str) -> None:
        files[path] = body.encode("utf-8")

    def md_cell(value) -> str:
        return str(value if value is not None else "—").replace("|", "\\|").replace("\r", " ").replace("\n", " ")

    def stage_output(stage: dict) -> str:
        return docs.stage_output_status(conn, stage)[0]

    def stage_status(stage: dict) -> str:
        return {"locked": "لم تبدأ", "active": "نشطة", "completed": "مكتملة"}.get(stage["status"], stage["status"])

    def output_status(value: str) -> str:
        return {"none": "لا توجد مخرجات بعد", "draft": "مسودة", "review": "قيد المراجعة",
                "approved": "معتمدة"}.get(value, value)

    def document_export_path(document: dict, stage: dict, version: dict) -> str:
        name = document["document_type"]
        if document["module_id"]:
            module = str(document["module_id"])
            slug = re.sub(r"[^A-Za-z0-9_-]+", "-", module).strip("-_")[:48] or "unit"
            name += f"-{slug}-{sha256_hex(module)[:8]}"
        return (f"documents/{STAGE_DIR[stage['stage_key']]}/{name}/"
                f"v{int(version['version_number']):04d}-{version['approval_status']}.md")

    current_label = STAGE_TITLES.get(current["stage_key"], "—") if current else "اكتمل المشروع"
    overview = ["# نظرة عامة على المشروع", "", f"- **المشروع:** {project['name']}",
                f"- **الحالة:** {'مكتمل' if project['status'] == 'completed' else 'قيد العمل'}",
                f"- **المرحلة الحالية:** {current_label}", f"- **التقدم المحسوب من السجلات:** {progress:.1f}%",
                f"- **أُنشئ:** {project['created_at']}", f"- **آخر تحديث:** {project['updated_at']}", "",
                "## الفكرة الأصلية", "", project["initial_idea"], "",
                "## حالة المراحل والمخرجات", "", "| المرحلة | الحالة | المخرج الحالي | التقدم |", "|---|---|---|---:|"]
    for stage in stages:
        pstate = progress_by_key.get(stage["stage_key"], {})
        overview.append(f"| {STAGE_TITLES.get(stage['stage_key'], stage['stage_key'])} | {stage_status(stage)} | "
                        f"{output_status(stage_output(stage))} | {pstate.get('percent', 0):g}% |")
    overview += ["", "### حقول لم تُسجّل منفصلة", "", "يحتوي سجل المشروع على الفكرة الأصلية ومخرجات المراحل الموضحة أدناه. "
                 "لا تُخزَّن حقول مستقلة للوصف أو الأهداف أو المنصات أو النطاق في نموذج المشروع الحالي؛ لذلك لم تُنشأ لها قيم تخمينية."]
    put("project-overview.md", "\n".join(overview) + "\n")

    # Preserve all document versions as readable Markdown with explicit lifecycle metadata.
    for document in document_rows:
        stage = stage_by_id[document["stage_id"]]
        doc_versions = versions_by_doc.get(document["id"], [])
        for version in doc_versions:
            rel = document_export_path(document, stage, version)
            content = docs.read_content(conn, store, version["id"])
            header = (f"# {document['title']} — v{version['version_number']}\n\n"
                      f"- **المسار الأصلي:** `{md_cell(document['file_path'])}`\n"
                      f"- **حالة الاعتماد:** {version['approval_status']}\n"
                      f"- **تاريخ الإنشاء:** {version['created_at']}\n"
                      f"- **أنشأه:** {version['created_by']}\n"
                      f"- **ملخص التغيير:** {md_cell(version['change_summary'])}\n\n---\n\n")
            put(rel, header + content)

    # Only materialize a stage folder when there is actual saved work for it.
    for stage in stages:
        sid, key = stage["id"], stage["stage_key"]
        base = STAGE_DIR[key]
        sm = messages_by_stage.get(sid, [])
        sq = questions_by_stage.get(sid, [])
        stage_docs = [d for d in document_rows if d["stage_id"] == sid]
        stage_mem = memory_by_stage.get(sid, [])
        if sm:
            lines = [f"# سجل المحادثة — {STAGE_TITLES[key]}", ""]
            for message in sm:
                lines.extend([f"## {message['sequence_number']}. {'المستخدم' if message['role'] == 'user' else 'المساعد'} — "
                              f"{message['created_at']} ({message['kind']})", "", message["content"], ""])
            put(f"{base}/conversation.md", "\n".join(lines))
        if sq:
            lines = [f"# الأسئلة والأجوبة — {STAGE_TITLES[key]}", ""]
            for i, question in enumerate(sq, 1):
                lines += [f"## {i}. {question['question_text']}", "", f"- **الحالة:** {question['status']}",
                          f"- **الفرضية:** {question['hypothesis'] or '—'}",
                          f"- **تخمين المساعد:** {question['guess'] or '—'}",
                          f"- **سبب السؤال:** {question['reason'] or '—'}",
                          f"- **الثقة:** {question['confidence'] if question['confidence'] is not None else '—'}",
                          f"- **الموضوع:** {question['topic'] or '—'}", ""]
                qanswers = answers_by_question.get(question["id"], [])
                if qanswers:
                    lines += ["### إجابات المستخدم"]
                    for answer in qanswers:
                        lines += [f"#### الإصدار {answer['version']} — {answer['created_at']}", "",
                                  f"التصنيف: **{answer['classification']}** · مصدر التصنيف: {answer['classified_by']}", "",
                                  answer["answer_text"], ""]
                else:
                    lines += ["**لا توجد إجابة محفوظة.**", ""]
            put(f"{base}/questions-and-answers.md", "\n".join(lines))
        # Stage-specific handoff documents are copies of actual stored versions, labelled honestly.
        selected_type = {"interview": "statement_of_intent", "idea-refine": "idea_refinement",
                         "spec": "specification", "planning": "plan"}.get(key)
        selected_docs = [d for d in stage_docs if d["document_type"] == selected_type]
        if selected_docs:
            lines = [f"# مخرجات {STAGE_TITLES[key]}", ""]
            for document in selected_docs:
                dvs = versions_by_doc.get(document["id"], [])
                approved = [v for v in dvs if v["approval_status"] == "approved"]
                chosen = approved[-1] if approved else (dvs[-1] if dvs else None)
                if not chosen:
                    continue
                status_ar = output_status(chosen["approval_status"])
                lines += [f"## {document['title']} — {status_ar} (v{chosen['version_number']})", "",
                          docs.read_content(conn, store, chosen["id"]), ""]
            if len(lines) > 2:
                name = {"interview": "interview-results.md", "idea-refine": "refined-idea.md",
                        "spec": "technical-specification.md", "planning": "implementation-plan.md"}[key]
                put(f"{base}/{name}", "\n".join(lines))
        if key == "planning":
            todo_docs = [d for d in stage_docs if d["document_type"] == "todo"]
            if todo_docs:
                lines = ["# قائمة المهام", ""]
                for document in todo_docs:
                    dvs = versions_by_doc.get(document["id"], [])
                    approved = [v for v in dvs if v["approval_status"] == "approved"]
                    chosen = approved[-1] if approved else (dvs[-1] if dvs else None)
                    if chosen:
                        lines += [f"## {document['title']} — {output_status(chosen['approval_status'])} (v{chosen['version_number']})", "",
                                  docs.read_content(conn, store, chosen["id"]), ""]
                if len(lines) > 2:
                    put(f"{base}/tasks.md", "\n".join(lines))
        if key == "spec" and requirements:
            lines = ["# متطلبات مستخرجة من المواصفات المعتمدة", "", "| المفتاح | النوع | الأولوية | الحالة | المتطلب |", "|---|---|---|---|---|"]
            for req in requirements:
                lines.append(f"| {md_cell(req['req_key'])} | {md_cell(req['requirement_type'])} | {req['priority']} | {req['status']} | {md_cell(req['description'])} |")
            put(f"{base}/requirements.md", "\n".join(lines) + "\n")
        if stage_mem:
            lines = [f"# معلومات وفرضيات مسجلة — {STAGE_TITLES[key]}", ""]
            for item in stage_mem:
                lines += [f"## {item['memory_type']} — {item['status']} (v{item['version']})", "", item["content"],
                          f"", f"المصدر: {item['source_type']} · {item['created_at']}", ""]
            put(f"{base}/assumptions-and-notes.md", "\n".join(lines))
        runtime = jload(stage["runtime"], {})
        if key == "idea-refine":
            phase_records = []
            for message in sm:
                meta = jload(message["meta"], {})
                phase = meta.get("stage") if isinstance(meta.get("stage"), dict) else {}
                if any(phase.get(field) for field in ("how_might_we", "variations", "directions", "recommended")):
                    phase_records.append((message, phase))
            if phase_records:
                lines = ["# نتائج استكشاف الفكرة وتقييم الاتجاهات", ""]
                for message, phase in phase_records:
                    lines += [f"## {phase.get('phase') or message['kind']} — {message['created_at']}", ""]
                    if phase.get("how_might_we"):
                        lines += [f"**How Might We:** {phase['how_might_we']}", ""]
                    for variation in phase.get("variations") or []:
                        if isinstance(variation, dict):
                            lines += [f"### {variation.get('title') or variation.get('lens') or 'بديل'}", "",
                                      variation.get("story", ""), ""]
                    for direction in phase.get("directions") or []:
                        if isinstance(direction, dict):
                            lines += [f"### {direction.get('name') or 'اتجاه'}", "",
                                      f"- الملخص: {direction.get('summary') or '—'}",
                                      f"- قيمة المستخدم: {direction.get('user_value') or '—'}",
                                      f"- الجدوى: {direction.get('feasibility') or '—'}",
                                      f"- التميّز: {direction.get('differentiation') or '—'}",
                                      f"- الافتراضات: {direction.get('bets') or '—'}",
                                      f"- ما قد يفشل: {direction.get('could_kill') or '—'}",
                                      f"- ما لا يغطيه: {direction.get('ignoring') or '—'}", ""]
                    if phase.get("recommended"):
                        lines += [f"**الاتجاه الموصى به:** {phase['recommended']}", ""]
                put(f"{base}/ideas-and-directions.md", "\n".join(lines))
        if key == "spec":
            assumptions = []
            for message in sm:
                meta = jload(message["meta"], {})
                phase = meta.get("stage") if isinstance(meta.get("stage"), dict) else {}
                if phase.get("step") == "assumptions":
                    assumptions.extend(phase.get("assumptions") or [])
            modules = runtime.get("modules") or runtime.get("modules_preview") or []
            if assumptions or modules:
                lines = ["# افتراضات وخريطة القدرات", ""]
                if assumptions:
                    lines += ["## الافتراضات", ""]
                    for item in assumptions:
                        if isinstance(item, dict):
                            lines.append(f"- **{item.get('classification') or 'غير مصنّف'}:** {item.get('text') or item.get('content') or '—'}")
                        else:
                            lines.append(f"- {item}")
                    lines.append("")
                if modules:
                    lines += [f"## الوحدات — حالة الخريطة: {runtime.get('map_status') or 'غير محددة'}", "",
                              "| الوحدة | المسؤولية | تعتمد على |", "|---|---|---|"]
                    for module in modules:
                        if isinstance(module, dict):
                            lines.append(f"| {md_cell(module.get('id'))} | {md_cell(module.get('responsibility'))} | "
                                         f"{md_cell(', '.join(module.get('depends_on') or []))} |")
                put(f"{base}/assumptions-and-capabilities.md", "\n".join(lines) + "\n")

    # Project-wide engineering history: every persisted decision, memory item and progress event.
    if decisions:
        lines = ["# سجل القرارات", ""]
        for decision in decisions:
            stage = stage_by_id.get(decision["stage_id"])
            lines += [f"## {decision['title']} — v{decision['version']} ({decision['status']})", "",
                      decision["description"], "", f"**السبب:** {decision['rationale'] or '—'}",
                      f"**المرحلة:** {STAGE_TITLES.get(stage['stage_key'], '—') if stage else 'عام'} · "
                      f"**أُنشئ:** {decision['created_at']} · **اعتمد:** {decision['approved_at'] or '—'}", ""]
            if decision["modification_reason"]:
                lines += [f"سبب تعديل الإصدار: {decision['modification_reason']}", ""]
        put("engineering-record/decisions.md", "\n".join(lines))
    unscoped_memory = [m for m in memories if m["stage_id"] is None]
    if unscoped_memory:
        lines = ["# معلومات عامة مسجلة عن المشروع", ""]
        for item in unscoped_memory:
            lines += [f"## {item['memory_type']} — {item['status']} (v{item['version']})", "", item["content"],
                      f"", f"المصدر: {item['source_type']} · {item['created_at']}", ""]
        put("engineering-record/project-notes.md", "\n".join(lines))
    if document_rows:
        lines = ["# المستندات وإصداراتها", "", "| المستند | المرحلة | الإصدار | الحالة | الإصدار الحالي؟ | مسار الحزمة |", "|---|---|---:|---|---|---|"]
        for document in document_rows:
            stage = stage_by_id[document["stage_id"]]
            for version in versions_by_doc.get(document["id"], []):
                rel = document_export_path(document, stage, version)
                current_marker = "نعم" if version["id"] == document["current_version_id"] else "لا"
                lines.append(f"| {md_cell(document['title'])} | {STAGE_TITLES[stage['stage_key']]} | {version['version_number']} | "
                             f"{version['approval_status']} | {current_marker} | `{rel}` |")
        put("engineering-record/document-register.md", "\n".join(lines) + "\n")
    if approvals or transitions or events:
        lines = ["# سجل التقدم والاعتمادات", ""]
        for approval in approvals:
            lines.append(f"- اعتماد {approval['title']} v{approval['artifact_version']} ضمن {STAGE_TITLES[approval['stage_key']]} "
                         f"({approval['approved_at']}) — {approval['note'] or 'دون ملاحظة'}")
        if approvals:
            lines.append("")
        for transition in transitions:
            frm = stage_by_id.get(transition["from_stage_id"])
            to = stage_by_id.get(transition["to_stage_id"])
            lines.append(f"- انتقال `{transition['kind']}`: {STAGE_TITLES.get(frm['stage_key']) if frm else 'بداية'} → "
                         f"{STAGE_TITLES.get(to['stage_key']) if to else 'نهاية'} — {transition['created_at']} — {transition['reason'] or '—'}")
        if transitions:
            lines.append("")
        if events:
            lines += ["## الأحداث المسجلة", ""]
            for event in events:
                lines.append(f"- #{event['sequence_number']} {event['created_at']} — {event['event_type']} "
                             f"({event['entity_type']}; الفاعل: {event['actor']})")
        put("engineering-record/progress-and-approvals.md", "\n".join(lines) + "\n")

    stage_lines = [f"| {STAGE_TITLES[s['stage_key']]} | {stage_status(s)} | {output_status(stage_output(s))} |"
                   for s in stages]
    readme = ["# حزمة تسليم المشروع", "", f"**المشروع:** {project['name']}",
              f"**المرحلة الحالية:** {current_label}", f"**التقدم المسجل:** {progress:.1f}%", "",
              "## محتويات الحزمة", "", "- `project-overview.md`: الفكرة وحالة المشروع والمراحل.",
              "- مجلدات المراحل: المحادثات والأسئلة والأجوبة والنتائج المسجلة فقط.",
              "- `documents/`: محتوى كل إصدار فعلي من مستندات المشروع، مع رقم الإصدار وحالة المراجعة.",
              "- `engineering-record/`: القرارات والذاكرة العامة والوثائق والتقدم والاعتمادات، عند توفرها.", "",
              "## حالة الإنجاز", "", "| المرحلة | الحالة | حالة المخرج |", "|---|---|---|", *stage_lines,
              "", "لا تحتوي هذه الحزمة على ملفات تشغيل SpecStudio أو قاعدة بياناته أو ملفات المهارات. "
              "الحالات المعروضة مأخوذة من السجلات الحالية؛ المسودات والمخرجات قيد المراجعة موضحة بهذه الصفة ولا تُعرض كمعتمدة."]
    put("README.md", "\n".join(readme) + "\n")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, body in sorted(files.items()):
            info = zipfile.ZipInfo(f"project-export/{path}", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 & 0xFFFF) << 16
            archive.writestr(info, body)
    return buf.getvalue()


class ImportRejected(ApiError):
    def __init__(self, message: str, **details):
        super().__init__(400, "import_rejected", message, details)


# ------------------------------------------------------------------------ export
def _dump_rows(conn, project_id: str) -> dict:
    data: dict[str, list[dict]] = {}
    for t in TABLES:
        col = "id" if t == "projects" else "project_id"
        cur = conn.execute(f"SELECT * FROM {t} WHERE {col}=?", (project_id,))
        data[t] = [dict(r) for r in cur.fetchall()]
    for p in data["projects"]:
        p["owner_id"] = None                                 # ownership is re-assigned on import; never exported
    return data


def _skills_used(conn, project_id: str, registry: SkillRegistry) -> list[dict]:
    out = []
    for r in conn.execute("SELECT DISTINCT sv.* FROM skill_versions sv WHERE sv.id IN (SELECT skill_version_id FROM stages WHERE project_id=?) "
                          "OR sv.id IN (SELECT skill_version_id FROM agent_runs WHERE project_id=?)", (project_id, project_id)).fetchall():
        out.append(dict(r))
    return out


def export_legacy_restore_archive(conn, store: FileStore, registry: SkillRegistry, project_id: str) -> tuple[bytes, dict]:
    """Create the former internal restore archive format; never used by the project export route."""
    p = dict(conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone())
    data = _dump_rows(conn, project_id)
    files: dict[str, bytes] = {}

    def put(path: str, content: str | bytes) -> None:
        files[path] = content.encode("utf-8") if isinstance(content, str) else content

    def pj(path: str, obj) -> None:
        put(path, json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    stages = sorted(data["stages"], key=lambda s: s["ordinal"])
    stage_by_id = {s["id"]: s for s in stages}
    msgs = sorted(data["messages"], key=lambda m: (m["stage_id"], m["sequence_number"]))

    # documents (all versions' content + latest/approved convenience copies)
    doc_by_id = {d["id"]: d for d in data["documents"]}
    for v in data["document_versions"]:
        d = doc_by_id[v["document_id"]]
        put(f"history/document-versions/{d['id']}/v{v['version_number']:04d}.md", store.read(v["storage_path"], v["checksum"]))
    for d in data["documents"]:
        best = None
        for v in data["document_versions"]:
            if v["document_id"] == d["id"] and v["approval_status"] == "approved" and (best is None or v["version_number"] > best["version_number"]):
                best = v
        cur = next((v for v in data["document_versions"] if v["id"] == d["current_version_id"]), None)
        pick = best or cur
        if pick:
            put(d["file_path"], store.read(pick["storage_path"], pick["checksum"]))

    # per-stage conversation + Q/A + hypotheses
    answers = data["answers"]
    for s in stages:
        base = STAGE_DIR[s["stage_key"]]
        sm = [m for m in msgs if m["stage_id"] == s["id"]]
        lines = [f"# {s['stage_key']} — conversation", ""]
        for m in sm:
            lines += [f"## [{m['sequence_number']}] {m['role']} · {m['created_at']}", "", m["content"], ""]
        put(f"{base}/conversation.md", "\n".join(lines))
        if s["stage_key"] == "interview":
            qs = sorted([q for q in data["questions"] if q["stage_id"] == s["id"]], key=lambda q: (q["created_at"], q["ordinal"]))
            pj(f"{base}/questions.json", qs)
            pj(f"{base}/answers.json", sorted([a for a in answers if a["stage_id"] == s["id"]], key=lambda a: (a["question_id"], a["version"])))
            pj(f"{base}/hypotheses.json", [{"message_id": m["id"], "sequence": m["sequence_number"], "created_at": m["created_at"],
                                            **(jload(m["meta"], {}).get("hypothesis") or {})} for m in sm if m["role"] == "assistant" and (jload(m["meta"], {}).get("hypothesis"))])
        if s["stage_key"] == "idea-refine":
            pj(f"{base}/ideas.json", [{"message_id": m["id"], "sequence": m["sequence_number"], "phase": m["kind"],
                                       "variations": jload(m["meta"], {}).get("stage", {}).get("variations"),
                                       "directions": jload(m["meta"], {}).get("stage", {}).get("directions"),
                                       "recommended": jload(m["meta"], {}).get("stage", {}).get("recommended")}
                                      for m in sm if m["role"] == "assistant" and (jload(m["meta"], {}).get("stage", {}).get("variations") or jload(m["meta"], {}).get("stage", {}).get("directions"))])

    mem = data["project_memory"]
    approved_dec = [d for d in data["decisions"] if d["status"] == "approved"]
    pj("memory/project-state.json", state.get(conn, project_id))
    pj("memory/focus-contract.json", (sorted(data["focus_contracts"], key=lambda f: f["created_at"]) or [None])[-1])
    pj("memory/decisions.json", sorted(data["decisions"], key=lambda d: (d["decision_key"], d["version"])))
    pj("memory/requirements.json", data["requirements"])
    pj("memory/assumptions.json", [m for m in mem if m["memory_type"] in ("assumption", "suggestion", "open_question", "contradiction", "constraint")])
    pj("memory/context-index.json", data["context_index"])
    pj("memory/project-memory.json", mem)
    put("history/events.jsonl", "".join(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n" for e in sorted(data["project_events"], key=lambda e: e["sequence_number"])))
    pj("history/stage-transitions.json", sorted(data["stage_transitions"], key=lambda t: t["created_at"]))
    pj("history/approvals.json", sorted(data["approvals"], key=lambda a: a["approved_at"]))
    pj("history/changes.json", [{"document_id": v["document_id"], "path": doc_by_id[v["document_id"]]["file_path"], "version": v["version_number"],
                                 "created_at": v["created_at"], "created_by": v["created_by"], "summary": v["change_summary"],
                                 "status": v["approval_status"], "checksum": v["checksum"], "skill_version_id": v["skill_version_id"]}
                                for v in sorted(data["document_versions"], key=lambda v: v["created_at"])])
    pj("history/agent-runs.json", data["agent_runs"])
    pj("project.json", {"id": p["id"], "name": p["name"], "initial_idea": p["initial_idea"], "status": p["status"], "language": p["language"],
                        "created_at": p["created_at"], "updated_at": p["updated_at"], "schema_version": p["schema_version"], "skill_pack": p["skill_pack"],
                        "current_stage": stage_by_id.get(p["current_stage_id"], {}).get("stage_key")})
    pj("database/records.json", {"format": FORMAT, "schema_version": SCHEMA_VERSION, "tables": data})

    # the pinned skill files (verbatim) that produced these outputs — inert data
    skills = _skills_used(conn, project_id, registry)
    pj("skills/skill-versions.json", [{k: v for k, v in s.items() if k != "id"} | {"id": s["id"], "manifest": jload(s["manifest"], {})} for s in skills])
    for s in skills:
        pack = registry.packs.get(s["version"])
        if not pack:
            continue
        sk = pack.lock["skills"].get(s["skill_id"])
        for f in sk["files"]:
            try:
                text = read_verified(pack, s["skill_id"], f["path"], allow_script=True)
            except Exception:  # noqa: BLE001 — export must not fail because a pinned file went missing; the manifest records it
                continue
            put(f"skills/{s['skill_id']}/{s['version']}/{f['path']}", text)

    manifest = {
        "format": FORMAT, "format_version": FORMAT_VERSION, "schema_version": SCHEMA_VERSION, "exported_at": now(),
        "project": {"id": p["id"], "name": p["name"]},
        "skill_pack": p["skill_pack"],
        "skills": [{"skill_id": s["skill_id"], "version": s["version"], "source_commit": s["source_commit"], "source_repository": s["source_repository"],
                    "license": s["license"], "checksum": s["checksum"]} for s in skills],
        "counts": {t: len(data[t]) for t in TABLES},
        "files": [{"path": path, "sha256": sha256_hex(b), "size": len(b)} for path, b in sorted(files.items())],
        "contains_secrets": False,
    }
    put("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, b in sorted(files.items()):
            zi = zipfile.ZipInfo(f"project/{path}", date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o100644 & 0xFFFF) << 16
            z.writestr(zi, b)
    return buf.getvalue(), manifest


# ------------------------------------------------------------------------ import

def _write_version(store: FileStore, project_id: str, document_id: str, number: int, content: bytes) -> tuple[str, str, int]:
    text = content.decode("utf-8")
    try:
        return store.write_version(project_id, document_id, number, text)
    except FileExistsError:                     # files survived a database loss: accept only byte-identical content
        rel = f"{project_id}/{document_id}/v{number:04d}.md"
        if sha256_hex(store.read(rel)) != sha256_hex(text):
            raise ImportRejected("يوجد ملف مختلف في المخزن بالمسار نفسه؛ لا يمكن الاستيراد فوقه", path=rel) from None
        return rel, sha256_hex(text), len(content)

def _read_zip(blob: bytes, max_total: int) -> dict[str, bytes]:
    if not blob.startswith(b"PK"):
        raise ImportRejected("الملف ليس أرشيف ZIP صالحًا")
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile as e:
        raise ImportRejected("أرشيف ZIP تالف") from e
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ImportRejected("عدد الملفات داخل الأرشيف كبير جدًا")
    if sum(i.file_size for i in infos) > max_total * 4:
        raise ImportRejected("حجم الأرشيف بعد الفك كبير جدًا")
    out: dict[str, bytes] = {}
    total = 0
    for i in infos:
        if i.is_dir():
            continue
        name = i.filename
        if (name.startswith("/") or "\\" in name or re.match(r"^[A-Za-z]:", name) or any(part in ("..", "") for part in name.split("/")[:-1] + [name.split("/")[-1]])):
            raise ImportRejected("مسار غير آمن داخل الأرشيف", path=name[:120])
        mode = (i.external_attr >> 16) & 0xFFFF
        if mode and stat.S_ISLNK(mode):
            raise ImportRejected("الأرشيف يحتوي روابط رمزية (غير مسموح)", path=name[:120])
        if i.flag_bits & 0x1:
            raise ImportRejected("الأرشيف مشفّر بكلمة مرور وغير مدعوم")
        with z.open(i) as f:
            data = f.read(max_total + 1)
        if len(data) > max_total:
            raise ImportRejected("ملف داخل الأرشيف أكبر من الحد المسموح", path=name[:120])
        total += len(data)
        if total > max_total * 4:
            raise ImportRejected("حجم الأرشيف بعد الفك كبير جدًا")
        out[name] = data
    roots = {n.split("/", 1)[0] for n in out}
    if roots != {"project"}:
        raise ImportRejected("بنية الأرشيف غير مطابقة (يجب أن يكون كل شيء داخل project/)")
    return {n[len("project/"):]: b for n, b in out.items()}


def _verify_manifest(files: dict[str, bytes]) -> dict:
    if "manifest.json" not in files:
        raise ImportRejected("manifest.json غير موجود")
    try:
        manifest = json.loads(files["manifest.json"])
    except ValueError as e:
        raise ImportRejected("manifest.json غير صالح") from e
    if manifest.get("format") != FORMAT:
        raise ImportRejected("الأرشيف ليس تصدير مشروع من هذا النظام")
    if not isinstance(manifest.get("format_version"), int) or manifest["format_version"] > FORMAT_VERSION:
        raise ImportRejected("إصدار صيغة التصدير أحدث مما يدعمه هذا النظام")
    if not isinstance(manifest.get("schema_version"), int) or manifest["schema_version"] > SCHEMA_VERSION:
        raise ImportRejected("إصدار مخطط البيانات أحدث مما يدعمه هذا النظام")
    listed = {}
    for f in manifest.get("files", []):
        if not isinstance(f, dict) or not isinstance(f.get("path"), str):
            raise ImportRejected("قائمة الملفات في manifest غير صالحة")
        listed[f["path"]] = f
    for path, f in listed.items():
        if path not in files:
            raise ImportRejected("ملف مذكور في manifest مفقود من الأرشيف", path=path[:120])
        if sha256_hex(files[path]) != f.get("sha256") or len(files[path]) != f.get("size"):
            raise ImportRejected("فشل التحقق من البصمة (الملف عُدّل أو تالف)", path=path[:120])
    extra = set(files) - set(listed) - {"manifest.json"}
    if extra:
        raise ImportRejected("الأرشيف يحتوي ملفات غير مسجّلة في manifest", path=sorted(extra)[0][:120])
    return manifest


def _validate_records(rec: dict) -> dict[str, list[dict]]:
    if not isinstance(rec, dict) or rec.get("format") != FORMAT or not isinstance(rec.get("tables"), dict):
        raise ImportRejected("database/records.json غير صالح")
    t = rec["tables"]
    for name in TABLES:
        if not isinstance(t.get(name), list) or not all(isinstance(r, dict) for r in t[name]):
            raise ImportRejected(f"الجدول {name} مفقود أو غير صالح في السجلات")
    if len(t["projects"]) != 1:
        raise ImportRejected("يجب أن يحتوي الأرشيف مشروعًا واحدًا")
    if len(t["stages"]) != 4:
        raise ImportRejected("المراحل الأربع مطلوبة")
    return t


def import_project(conn, store: FileStore, registry: SkillRegistry, settings: Settings, blob: bytes, user_id: str) -> dict:
    files = _read_zip(blob, settings.max_import_bytes)
    manifest = _verify_manifest(files)
    try:
        records = json.loads(files["database/records.json"])
    except (KeyError, ValueError) as e:
        raise ImportRejected("database/records.json مفقود أو تالف") from e
    t = _validate_records(records)
    proj = t["projects"][0]
    if not UUID_RE.match(str(proj.get("id", ""))):
        raise ImportRejected("معرّف المشروع غير صالح")

    # every id in the archive must be a well-formed UUID before we touch the database
    for name in TABLES:
        for r in t[name]:
            if not UUID_RE.match(str(r.get("id", ""))):
                raise ImportRejected(f"معرّف غير صالح في الجدول {name}")

    # skill versions: the pack that produced the outputs must be installed here (never silently substitute another version)
    sv_rows = jload(files.get("skills/skill-versions.json", b"[]").decode("utf-8"), [])
    sv_map: dict[str, str] = {}
    for s in sv_rows:
        local = conn.execute("SELECT id, checksum, availability FROM skill_versions WHERE skill_id=? AND version=?", (s["skill_id"], s["version"])).fetchone()
        if not local:
            raise ImportRejected(f"حزمة المهارات {s['skill_id']}@{s['version']} غير مثبّتة على هذا الخادم؛ ثبّت الإصدار نفسه أولًا", skill=s["skill_id"], version=s["version"])
        if local["checksum"] != s["checksum"]:
            raise ImportRejected("بصمة المهارة في الأرشيف تختلف عن المثبّتة محليًا لنفس الإصدار", skill=s["skill_id"])
        sv_map[s["id"]] = local["id"]
    needed_sv = {r["skill_version_id"] for r in t["stages"]} | {r["skill_version_id"] for r in t["agent_runs"]} | {r["skill_version_id"] for r in t["document_versions"] if r.get("skill_version_id")}
    if not needed_sv <= set(sv_map):
        raise ImportRejected("سجلات تشير إلى إصدار مهارة غير مذكور في الأرشيف")

    # id strategy: keep ids when the project does not exist here (exact restore), otherwise remap every id
    collide = conn.execute("SELECT 1 FROM projects WHERE id=?", (proj["id"],)).fetchone() is not None
    idmap: dict[str, str] = {}
    if collide:
        for name in TABLES:
            for r in t[name]:
                idmap[r["id"]] = new_id()
    mp = lambda v: idmap.get(v, v) if isinstance(v, str) else v            # noqa: E731

    def remap_json(text: str | None) -> str | None:
        if not idmap or not text:
            return text
        return UUID_ANY.sub(lambda m: idmap.get(m.group(0), m.group(0)), text)

    # document version bodies: re-verify checksum against the stored rows
    versions_content: dict[str, bytes] = {}
    for v in t["document_versions"]:
        d = next((x for x in t["documents"] if x["id"] == v["document_id"]), None)
        if d is None:
            raise ImportRejected("إصدار وثيقة بلا وثيقة")
        path = f"history/document-versions/{d['id']}/v{int(v['version_number']):04d}.md"
        if path not in files:
            raise ImportRejected("محتوى إصدار وثيقة مفقود", path=path[:120])
        if sha256_hex(files[path]) != v["checksum"]:
            raise ImportRejected("بصمة إصدار وثيقة لا تطابق سجله", path=path[:120])
        versions_content[v["id"]] = files[path]

    new_pid = mp(proj["id"])
    ts = now()
    written: list[str] = []
    try:
        with tx(conn):
            conn.execute("PRAGMA defer_foreign_keys=ON")
            for name in TABLES:
                for orig in t[name]:
                    r = dict(orig)
                    r["id"] = mp(orig["id"])
                    if name == "projects":
                        r["owner_id"] = user_id
                        r["current_stage_id"] = mp(r.get("current_stage_id"))
                        if collide:
                            r["name"] = f"{r['name']} (مستورد)"[:200]
                    else:
                        r["project_id"] = new_pid
                    for col, val in list(r.items()):
                        if isinstance(val, str) and col.endswith("_id") and col not in ("owner_id", "project_id", "skill_version_id", "approval_batch_id", "created_by_user_id"):
                            r[col] = mp(val)         # includes entity_id / source_id; non-uuid values (decision keys) are left as they are
                        elif col in JSON_COLS.get(name, []):
                            r[col] = remap_json(val)
                    if name == "agent_runs":
                        r["retry_of"] = mp(r.get("retry_of"))
                    if r.get("skill_version_id"):
                        r["skill_version_id"] = sv_map[r["skill_version_id"]]
                    if name == "document_versions":
                        rel, _cs, _size = _write_version(store, new_pid, r["document_id"], int(r["version_number"]), versions_content[orig["id"]])
                        written.append(rel)
                        r["storage_path"] = rel
                        r["created_by_user_id"] = user_id if r.get("created_by_user_id") else None
                    if name == "provenance_links" and r["source_type"] in ("document", "answer"):
                        r["source_ref"] = mp(r["source_ref"])
                    if name == "approvals":
                        r["approved_by"] = user_id
                    cols = list(r.keys())
                    conn.execute(f"INSERT INTO {name}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [r[c] for c in cols])
            seq = conn.execute("SELECT COALESCE(MAX(sequence_number),0) FROM project_events WHERE project_id=?", (new_pid,)).fetchone()[0]
            emit(conn, new_pid, "ProjectImported", "project", new_pid, {"original_project_id": proj["id"], "ids_remapped": collide,
                                                                      "exported_at": manifest.get("exported_at"), "last_event_sequence": seq}, actor="user")
            bad_fk = conn.execute("PRAGMA foreign_key_check").fetchall()
            if bad_fk:
                raise ImportRejected("فشل فحص سلامة العلاقات بعد الاستيراد (أرشيف غير متسق)", table=bad_fk[0][0])
            state.rebuild(conn, new_pid)
    except sqlite3.IntegrityError as e:
        raise ImportRejected("بيانات الأرشيف تخالف قيود قاعدة البيانات", detail=str(e)[:200]) from e
    return {"project_id": new_pid, "ids_remapped": collide, "name": conn.execute("SELECT name FROM projects WHERE id=?", (new_pid,)).fetchone()["name"]}
