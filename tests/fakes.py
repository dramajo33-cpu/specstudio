"""Test doubles: a scripted "model" that follows each skill's protocol well enough to drive the whole workflow,
plus realistic documents that pass the deterministic validators. NOTHING here talks to the network."""
from __future__ import annotations

import json
import re

from specstudio.ai.provider import AIProvider, ChatRequest, ChatResult, ProviderError

SOI = {
    "outcome": "تحويل فكرة المستخدم الأولية إلى حزمة هندسية جاهزة للتنفيذ دون كتابة كود.",
    "user": "مطوّر مستقل يبني منتجه الأول ويريد خطة واضحة قبل البرمجة.",
    "why_now": "لديه أسبوعان فقط قبل عرض أولي ولا يريد إعادة العمل لاحقًا.",
    "success": "يستطيع تسليم plan.md وtodo.md لوكيل برمجي ويحصل على نظام يعمل من أول مرة.",
    "constraint": "ميزانية صفر؛ استضافة ذاتية؛ مطوّر واحد.",
    "out_of_scope": "لا حسابات مدفوعة، لا تطبيق جوال، لا تعاون فوري بين عدة مستخدمين.",
}


def idea_doc() -> str:
    return """# Idea Refinement: مساعد التحضير الهندسي

## Problem Statement
كيف يمكننا مساعدة المطوّر المستقل على الانتقال من فكرة غامضة إلى خطة قابلة للتنفيذ دون إعادة عمل؟

## Recommended Direction
استوديو ويب بأربع مراحل مرتبطة بذاكرة دائمة وبوابات اعتماد صريحة.

## Target Users
مطوّرون مستقلون وفرق صغيرة تبدأ مشاريع جديدة.

## Value Proposition
تقليل إعادة العمل بإجبار الغموض على الظهور قبل كتابة السطر الأول من الكود.

## Key Assumptions to Validate
- [ ] المستخدمون مستعدون للإجابة عن أسئلة المقابلة (اختبار: 5 مقابلات تجريبية).
- [ ] خطة المهام تُستخدم فعلًا من وكيل برمجي (اختبار: تجربة على مشروعين).
- [ ] الذاكرة الدائمة تمنع تكرار الأسئلة (اختبار: مراجعة سجلات 10 جلسات).

## MVP Scope
المراحل الأربع، التصدير والاستيراد، وصفحة إعدادات المزوّد.

## Not Doing (and Why)
- لا تعاون فوري: يضاعف التعقيد ولا يخدم المستخدم الفرد الآن.
- لا توليد كود: خارج حدود المنتج ويخلط المراحل.

## Risks
- اعتماد المنتج على جودة نموذج خارجي.
- طول المقابلة قد يُشعر المستخدم بالإرهاق.

## Open Questions
- هل يحتاج المستخدم إلى مشاركة المشروع مع آخرين لاحقًا؟
"""


def spec_doc(name: str = "SpecStudio") -> str:
    return f"""# Spec: {name} — V1

## Objective
بناء استوديو ويب يحوّل الفكرة إلى حزمة مواصفات وخطة مهام. [Decision]

## User and Use Cases
- مطوّر مستقل ينشئ مشروعًا ويجيب عن أسئلة المقابلة ثم يعتمد المخرجات. [Fact]

## Functional Requirements
- P0: إنشاء مشروع بالاسم والفكرة فقط. [Fact]
- P0: حفظ كل إجابة في الخادم قبل إرسالها إلى المزوّد. [Decision]
- P1: تصدير المشروع كملف ZIP واستعادته. [Assumption]

## Non-Functional Requirements
- P1: زمن استجابة الواجهات غير الذكية أقل من 300 ملّي ثانية. [Suggestion]

## Technical Stack
- Python 3.12 وStarlette وSQLite. [Decision]
- واجهة JavaScript بلا إطار. [Suggestion]

## Architecture Requirements
- فصل محرك المهارات عن محوّل المزوّد. [Decision]

## Project Structure
```text
specstudio/
  app.py
  engine/
  services/
```

## Data Requirements
- مفاتيح UUID وقيود مفاتيح خارجية. [Decision]

## API and Integration Requirements
- كل طلبات الذكاء الاصطناعي تمر عبر الخادم فقط. [Fact]

## Security Requirements
- تشفير مفتاح المزوّد في السكون وعدم إرجاعه للمتصفح. [Decision]

## Testing Strategy
اختبارات وحدات للمدققات واختبار تدفق كامل بمزوّد وهمي.

## Commands
```bash
python -m pytest -q
python -m specstudio
```

## Code Style
```python
def total(items: list[int]) -> int:
    return sum(items)
```

## Boundaries
- Always: شغّل الاختبارات قبل كل دمج.
- Ask first: إضافة اعتمادية جديدة.
- Never: تخزين أسرار في المستودع.

## Success Criteria
- يستكمل المستخدم المراحل الأربع ويصدّر ZIP قابلًا للاستعادة.
- لا تظهر أي بيانات سرية في التصدير أو السجلات.

## Out of Scope
- التعاون الفوري (مؤجل للإصدار الثاني).

## Open Questions
- هل نحتاج إلى مصادقة خارجية؟
"""


def module_spec(mid: str) -> str:
    return f"""# Spec: {mid}

## Objective
وحدة {mid} ضمن النظام.

## Commands
```bash
python -m pytest tests/test_{mid.replace('-', '_')}.py -q
```

## Project Structure
```text
specstudio/{mid.replace('-', '_')}/
```

## Code Style
```python
def run() -> None:
    pass
```

## Testing Strategy
اختبار وحدة لكل سلوك رئيسي.

## Boundaries
- Always: اختبر الحدود.
- Ask first: تغيير العقد العام.
- Never: الوصول المباشر لقاعدة بيانات وحدة أخرى.

## Success Criteria
- تنجح الاختبارات الخاصة بالوحدة.
- لا تعتمد الوحدة إلا على ما ورد في الخريطة.
"""


CAP_MAP = """# Capability Map: SpecStudio

| Module id | Responsibility | Depends on |
|---|---|---|
| core-memory | قاعدة البيانات والذاكرة والإصدارات | — |
| skills-engine | تحميل المهارات وبناء السياق | core-memory |
| web-ui | واجهة المستخدم العربية | skills-engine |

Build order: core-memory → skills-engine → web-ui
"""


def _task(n: int, title: str, deps: str = "None", files: str = "`a.py`") -> str:
    return f"""## Task {n}: {title}

**Description:** تنفيذ {title}.

**Acceptance criteria:**
- [ ] يعمل السلوك المطلوب لـ {title}.
- [ ] تغطيه اختبارات.

**Verification:**
- [ ] `pytest -q` ينجح.

**Dependencies:** {deps}

**Files likely touched:** {files}

**Estimated scope:** S
"""


def plan_doc() -> str:
    tasks = "\n".join([_task(1, "هيكل المشروع"), _task(2, "مخطط قاعدة البيانات", "Task 1"), _task(3, "محرك المهارات", "Task 2"),
                       _task(4, "واجهة المشاريع", "Task 3"), _task(5, "التصدير والاستيراد", "Task 4")])
    return f"""# Implementation Plan: SpecStudio

Source spec: 03-specification/specification.md (v1)
Codebase inspection: none — plan is based on the approved specification

## Overview
خطة تنفيذ استوديو المواصفات على شكل شرائح رأسية.

## Architecture Decisions
- SQLite مصدرًا وحيدًا للحقيقة. السبب: بساطة وموثوقية.

## Dependency Graph
```text
Task 1 -> Task 2 -> Task 3 -> Task 4 -> Task 5
```

## Task List

### Phase 1: Foundation
- [ ] Task 1: هيكل المشروع
- [ ] Task 2: مخطط قاعدة البيانات

### Checkpoint: Foundation
- [ ] الاختبارات تنجح والبناء نظيف

### Phase 2: Core
- [ ] Task 3: محرك المهارات
- [ ] Task 4: واجهة المشاريع

### Checkpoint: Core
- [ ] التدفق الكامل يعمل

### Phase 3: Portability
- [ ] Task 5: التصدير والاستيراد

### Checkpoint: Complete
- [ ] كل معايير القبول متحققة

{tasks}
## Risks and Mitigations
| Risk | Impact | Mitigation |
|------|--------|------------|
| تغيّر واجهة المزوّد | Medium | عزل المحوّل واختباره بعقد ثابت |

## Open Questions
- هل نحتاج إلى مصادقة خارجية؟
"""


def todo_doc() -> str:
    return """# Todo

### Phase 1: Foundation
- [ ] Task 1: هيكل المشروع
- [ ] Task 2: مخطط قاعدة البيانات

### Checkpoint: Foundation
- [ ] الاختبارات تنجح

### Phase 2: Core
- [ ] Task 3: محرك المهارات
- [ ] Task 4: واجهة المشاريع

### Checkpoint: Core
- [ ] التدفق الكامل يعمل

### Phase 3: Portability
- [ ] Task 5: التصدير والاستيراد

### Checkpoint: Complete
- [ ] كل معايير القبول متحققة
"""


def _ctx_value(text: str, pat: str, default=None):
    m = re.search(pat, text)
    return m.group(1) if m else default


class ScriptedProvider(AIProvider):
    """Plays a perfect skill session. Behaviour switches (all test-controlled):
    decompose      — spec scope check answers "several capabilities" → capability map gate;
    fail_next      — number of upcoming chat() calls that raise a transient provider error;
    garbage_next   — number of upcoming replies that are not valid JSON (exercises the repair loop);
    always_garbage — never produce valid JSON (exercises the validation_failed path)."""

    name = "edenai"

    def __init__(self, decompose: bool = False):
        self.decompose = decompose
        self.fail_next = 0
        self.garbage_next = 0
        self.always_garbage = False
        self.keys_seen: list[str] = []
        self.calls: list[dict] = []
        self.valid_key_prefix = "good"

    # ---- AIProvider contract
    def test(self, api_key: str, model: str) -> None:
        if api_key.startswith("bad"):
            raise ProviderError("invalid_api_key", "مفتاح Eden AI غير صالح أو مرفوض", 401)
        if api_key.startswith("limit"):
            raise ProviderError("rate_limited", "تم تجاوز حدود الطلبات", 429)
        if api_key.startswith("net"):
            raise ProviderError("network_error", "تعذر الوصول", detail="timeout")
        if api_key.startswith("prov"):
            raise ProviderError("provider_error", "حدث خطأ من Eden AI", 500)

    def chat(self, api_key: str, req: ChatRequest, timeout: float) -> ChatResult:
        self.keys_seen.append(api_key)
        if self.fail_next > 0:
            self.fail_next -= 1
            raise ProviderError("network_error", "تعذر الوصول إلى خدمة Eden AI", detail="timeout")
        system, user = req.messages[0]["content"], req.messages[1]["content"]
        repair = req.messages[-1]["content"].startswith("VALIDATION FAILED")
        self.calls.append({"stage": _ctx_value(user, r"- stage: ([\w-]+) \(ordinal"), "repair": repair, "system_chars": len(system), "n_messages": len(req.messages),
                           "system": system, "user": user})
        if self.always_garbage or (self.garbage_next > 0 and not repair):
            if self.garbage_next > 0 and not repair:
                self.garbage_next -= 1
            return ChatResult(text="عذرًا، هذا ليس JSON.", model=req.model, usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
        env = self._turn(user)
        return ChatResult(text=json.dumps(env, ensure_ascii=False), model=req.model, usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}, finish_reason="stop")

    # ---- the scripted skills
    def _turn(self, ctx: str) -> dict:
        stage = _ctx_value(ctx, r"- stage: ([\w-]+) \(ordinal")
        rt = json.loads(_ctx_value(ctx, r"- runtime_state: (\{.*\})", "{}"))
        answers = ctx.count("USER ANSWER:")
        answered_ids = re.findall(r"\[QUESTION ANSWERED \| id=([0-9a-f\-]{36})\]", ctx)
        return {"interview": self._interview, "idea-refine": self._idea, "spec": self._spec, "planning": self._planning}[stage](rt, answers, answered_ids)

    @staticmethod
    def _hyp(text, conf, reason=""):
        h = {"text": text, "confidence": conf}
        if reason:
            h["reason"] = reason
        return h

    def _interview(self, rt, n, answered_ids):
        if n == 0:
            return {"message": "**HYPOTHESIS:** تريد أداة تحوّل فكرتك إلى خطة.\n**CONFIDENCE:** 40%\n\nQ: من سيستخدم هذا النظام فعليًا؟\nGUESS: أنت وحدك.",
                    "hypothesis": self._hyp("تريد أداة شخصية لتحويل الأفكار إلى خطط.", 40, "لا أعرف من المستخدم ولا سبب الاستعجال."),
                    "questions": [{"text": "من سيستخدم هذا النظام فعليًا في الأسبوع الأول؟", "guess": "أنت وحدك كمطوّر مستقل."}],
                    "memory": [{"type": "fact", "content": "ادعاء بلا مصدر موثّق", "source_ref": "not-a-real-id"}],
                    "stage": {"kind": "question"}}
        if n == 1:
            return {"message": "**HYPOTHESIS:** مطوّر مستقل بميزانية صفر.\n**CONFIDENCE:** 70%\n\nQ: ما الذي لن تقبل أن يفعله النظام أبدًا؟",
                    "analysis": "الإجابة تؤكد أن المستخدم فرد واحد.",
                    "hypothesis": self._hyp("مطوّر مستقل بميزانية صفر يريد خطة تُسلَّم لوكيل برمجي.", 70),
                    "questions": [{"text": "ما الذي لن تقبل أن يفعله النظام أبدًا حتى لو وفّر عليك الوقت؟", "guess": "كتابة الكود بدلًا عنك."}],
                    "memory": [{"type": "fact", "content": "المستخدم مطوّر مستقل", "source_ref": answered_ids[0] if answered_ids else "x"}],
                    "stage": {"kind": "question"}}
        return {"message": "هذا ما أفهمه الآن، هل هو صحيح؟", "hypothesis": self._hyp("مطوّر مستقل يريد حزمة تنفيذ دون كود.", 96),
                "stage": {"kind": "restate", "predict_next_three": True, "statement_of_intent": SOI}}

    def _idea(self, rt, n, answered_ids):
        if not rt.get("variations_given"):
            if n == 0:
                return {"message": "**How Might We** نساعد المطوّر على التخطيط قبل البرمجة؟",
                        "questions": [{"text": "من هو المستخدم الأدق لهذه الفكرة؟", "guess": "مطوّر مستقل"},
                                      {"text": "كيف يبدو النجاح بعد شهر؟", "guess": "خطة تُنفَّذ دون إعادة"},
                                      {"text": "ما القيود الصلبة؟", "guess": "ميزانية صفر"}],
                        "stage": {"phase": "understand_expand", "how_might_we": "كيف يمكننا مساعدة المطوّر على تخطيط مشروعه قبل البرمجة؟"}}
            lenses = ["inversion", "constraint_removal", "audience_shift", "simplification", "10x"]
            return {"message": "إليك خمسة تصورات مختلفة.", "stage": {"phase": "understand_expand", "variations": [
                {"lens": l, "title": f"تصور {i}", "story": f"سبب وجود التصور {i}"} for i, l in enumerate(lenses, 1)]}}
        if not rt.get("directions_given"):
            d = lambda name: {"name": name, "summary": "ملخص", "user_value": "عالية", "feasibility": "متوسطة", "differentiation": "ذاكرة دائمة",
                              "bets": "المستخدم يجيب عن الأسئلة", "could_kill": "إرهاق المقابلة", "ignoring": "التعاون"}
            return {"message": "اتجاهان بعد التقييم الصادق.", "stage": {"phase": "evaluate_converge", "directions": [d("الاستوديو الكامل"), d("المقابلة فقط")],
                                                                          "recommended": "الاستوديو الكامل"}}
        return {"message": "هذه الوثيقة النهائية للمراجعة.", "ready_for_review": True, "stage": {"phase": "sharpen_ship"},
                "documents": [{"type": "idea_refinement", "title": "Idea Refinement", "content": idea_doc(), "change_summary": "المسودة الأولى"}]}

    def _spec(self, rt, n, answered_ids):
        if not rt.get("assumptions_shown"):
            st = {"step": "assumptions", "decomposition": self.decompose,
                  "assumptions": [{"text": "مستخدم واحد لكل مشروع", "classification": "assumption"},
                                  {"text": "الاستضافة ذاتية", "classification": "assumption"},
                                  {"text": "المزوّد Eden AI فقط", "classification": "needs_confirmation"}]}
            if self.decompose:
                st["modules"] = [{"id": "core-memory", "responsibility": "ذاكرة", "depends_on": []}, {"id": "skills-engine", "responsibility": "مهارات", "depends_on": ["core-memory"]}]
            return {"message": "**ASSUMPTIONS I'M MAKING**\n1. ...", "stage": st, "memory": [{"type": "open_question", "content": "هل المزوّد الوحيد هو Eden AI؟"}]}
        if self.decompose and rt.get("map_status") != "approved":
            return {"message": "هذه خريطة القدرات المقترحة. أعتمدها قبل المتابعة.", "stage": {"step": "capability_map"},
                    "documents": [{"type": "capability_map", "title": "Capability Map", "content": CAP_MAP}]}
        docs_ = [{"type": "specification", "title": "Specification", "content": spec_doc()}]
        if self.decompose:
            docs_ += [{"type": "module_spec", "module_id": m["id"], "title": m["id"], "content": module_spec(m["id"])} for m in rt.get("modules", [])]
        return {"message": "المواصفات جاهزة للمراجعة.", "ready_for_review": True, "stage": {"step": "specify"}, "documents": docs_,
                "decisions": [{"key": "stack-python-sqlite", "title": "Python + SQLite", "description": "اعتماد Python وSQLite.", "rationale": "بساطة وموثوقية"}]}

    def _planning(self, rt, n, answered_ids):
        return {"message": "الخطة جاهزة. لم أفحص أي مستودع: الخطة مبنية على المواصفات.", "ready_for_review": True,
                "stage": {"codebase_inspected": False, "plan_intent": "new"},
                "documents": [{"type": "plan", "title": "plan", "content": plan_doc()}, {"type": "todo", "title": "todo", "content": todo_doc()}]}
