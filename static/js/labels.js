// Stage and domain labels are authored in both supported languages.
import { getLanguage } from './i18n.js';
export const STAGES = [
  { key: 'interview', n: 1, en: 'Interview Me', ar: 'المقابلة', skill: 'interview-me', blurb: 'استخراج ما تريده فعليًا لا ما وصفته فقط.', blurb_en: 'Uncover what you actually need, not only what you initially described.' },
  { key: 'idea-refine', n: 2, en: 'Idea Refine', ar: 'تحسين الفكرة', skill: 'idea-refine', blurb: 'تحويل النية المعتمدة إلى فكرة واضحة وقابلة للتقييم.', blurb_en: 'Turn the approved intent into a clear, assessable idea.' },
  { key: 'spec', n: 3, en: 'Spec-Driven Development', ar: 'المواصفات الهندسية', skill: 'spec-driven-development', blurb: 'مواصفات دقيقة قبل أي كود.', blurb_en: 'Precise specifications before any code.' },
  { key: 'planning', n: 4, en: 'Planning and Task Breakdown', ar: 'التخطيط وتفكيك المهام', skill: 'planning-and-task-breakdown', blurb: 'خطة ومهام صغيرة قابلة للتحقق.', blurb_en: 'A plan with small, verifiable tasks.' },
];
export const STAGE = Object.fromEntries(STAGES.map((s) => [s.key, s]));
export const stageName = (k) => (STAGE[k] ? (getLanguage() === 'en' ? STAGE[k].en : STAGE[k].ar) : k);
export const stageDescription = (k) => (STAGE[k] ? (getLanguage() === 'en' ? STAGE[k].blurb_en : STAGE[k].blurb) : '');

export const STAGE_STATUS = { locked: ['مقفلة', ''], active: ['نشطة', 'brand'], completed: ['مكتملة', 'ok'] };
export const PROJECT_STATUS = { active: ['نشط', 'brand'], completed: ['مكتمل', 'ok'] };
export const OUTPUT_STATUS = {
  none: ['لا مخرجات بعد', ''], missing: ['لم يُنتج', ''], draft: ['مسودة', 'warn'], review: ['قيد المراجعة', 'info'],
  approved: ['معتمد', 'ok'], superseded: ['مستبدَل', ''],
};
export const CLASSIFICATION = {
  unreviewed: ['غير مراجَع', ''], confirmed: ['حقيقة مؤكَّدة', 'ok'], assumption: ['افتراض', 'warn'], suggestion: ['اقتراح', 'info'],
};
export const QUESTION_STATUS = {
  draft: ['مسودة', ''], pending: ['معلّق', 'warn'], answered: ['مُجاب', 'ok'], needs_clarification: ['يحتاج توضيحًا', 'warn'],
  skipped: ['متخطّى', ''], cancelled: ['ملغى', ''],
};
export const DECISION_STATUS = { proposed: ['مقترح', 'info'], approved: ['معتمد', 'ok'], superseded: ['مستبدَل', ''], rejected: ['مرفوض', 'bad'] };
export const RUN_STATUS = {
  queued: ['في الانتظار', 'info'], running: ['قيد التنفيذ', 'warn'], succeeded: ['نجح', 'ok'], failed: ['فشل', 'bad'], interrupted: ['انقطع', 'bad'],
};
export const DOC_TYPES = {
  statement_of_intent: 'بيان النية', idea_refinement: 'وثيقة تحسين الفكرة', capability_map: 'خريطة القدرات',
  specification: 'وثيقة المواصفات', module_spec: 'مواصفات وحدة', plan: 'خطة التنفيذ', todo: 'قائمة المهام',
};
export const MSG_KINDS = {
  text: 'رسالة', answer: 'إجابة', question: 'سؤال', restate: 'بيان النية المقترح', step_back: 'مراجعة للخلف',
  understand_expand: 'فهم وتوسيع', evaluate_converge: 'تقييم وتقارب', sharpen_ship: 'صقل وتسليم',
  assumptions: 'الافتراضات', capability_map: 'خريطة القدرات', specify: 'المواصفات', plan: 'الخطة',
};
// حالات اتصال المزوّد (الحالات السبع المطلوبة)
export const PROVIDER_STATUS = {
  not_configured: { en: 'Not Configured', ar: 'لم تتم إضافة مفتاح', tone: '' },
  testing: { en: 'Testing', ar: 'جارٍ اختبار الاتصال', tone: 'info' },
  connected: { en: 'Connected', ar: 'نجح الاتصال والمصادقة', tone: 'ok' },
  invalid_api_key: { en: 'Invalid API Key', ar: 'المفتاح غير صالح أو مرفوض', tone: 'bad' },
  network_error: { en: 'Network Error', ar: 'تعذّر الوصول إلى الخدمة', tone: 'bad' },
  rate_limited: { en: 'Rate Limited', ar: 'تجاوز حدود الطلبات', tone: 'warn' },
  provider_error: { en: 'Provider Error', ar: 'حدث خطأ من مزوّد الذكاء الاصطناعي', tone: 'bad' },
};
export const EVENT_LABELS = {
  ProjectCreated: 'أُنشئ المشروع', StageCreated: 'أُنشئت مرحلة', StageActivated: 'فُعّلت مرحلة', StageApproved: 'اعتُمدت مرحلة',
  StageReopened: 'أُعيد فتح مرحلة', ProjectCompleted: 'اكتمل المشروع', AgentRunQueued: 'طُلب تشغيل المهارة',
  AgentRunSucceeded: 'نجح تشغيل المهارة', AgentRunFailed: 'فشل تشغيل المهارة', AgentRunInterrupted: 'انقطع التشغيل',
  AssistantMessageSaved: 'ردّ المساعد', MessageSaved: 'حُفظت رسالتك', AnswerSaved: 'حُفظت إجابة', AnswerEdited: 'عُدّلت إجابة',
  AnswerClassified: 'صُنّفت إجابة', QuestionAsked: 'طُرح سؤال', QuestionSkipped: 'تُخطّي سؤال', QuestionSuperseded: 'حلّ سؤال جديد محل سؤال',
  DocumentVersionCreated: 'إصدار وثيقة جديد', DocumentEdited: 'عُدّلت وثيقة', DocumentSubmittedForReview: 'أُرسلت وثيقة للمراجعة',
  DecisionProposed: 'اقتُرح قرار', DecisionApproved: 'اعتُمد قرار', DecisionRejected: 'رُفض قرار', DecisionModified: 'عُدّل قرار',
  CapabilityMapApproved: 'اعتُمدت خريطة القدرات', ReApproved: 'أُعيد اعتماد إصدار', StaleAcknowledged: 'أُكّدت صلاحية مخرج',
  PlanConflictResolved: 'حُسم تعارض الخطة', ProjectImported: 'استُعيد المشروع من ZIP',
};
export const VIOLATIONS = {
  fact_without_source: 'خُفِّض ادعاء «حقيقة» بلا مصدر موثّق إلى «افتراض».',
};
