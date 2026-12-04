// Plain-English presentation of the authoritative backend job state.
// Nothing here decides research outcomes: every status comes from
// `details.workflow` (backend job_state.project) and is only worded here.

export const ABSTENTION_MESSAGE = "No supported research gap identified. The findings analyzed in this run weren't enough to support one. This doesn't mean no gap exists in this research area.";

export const SUPPORTED_MEANING = 'Supported means the automated check found that the quoted source text backs the finding. It does not mean the finding is important, and it has not been checked by a person.';

// Tones are presentation only; each status keeps its own label and icon.
export const OUTCOMES = {
  running:             {tone:'running',  label:'In progress',            headline:'Research in progress'},
  gap_found:           {tone:'success',  label:'Provisional gap found',  headline:'A provisional research gap was proposed'},
  abstained:           {tone:'neutral',  label:'No gap proposed',        headline:'No supported research gap identified'},
  failed:              {tone:'danger',   label:'Failed',                 headline:'This run stopped because a step failed'},
  not_started:         {tone:'muted',    label:'Not started',            headline:'Research has not started'},
  no_usable_full_text: {tone:'muted',    label:'No usable full text',    headline:'No paper could be analyzed'},
  not_run:             {tone:'muted',    label:'Incomplete',             headline:'This run is incomplete'},
  not_eligible:        {tone:'muted',    label:'Not enough findings',    headline:'Not enough supported findings to look for gaps'},
  no_gap:              {tone:'neutral',  label:'No gap saved',           headline:'Completed without a saved research gap'},
};

const STAGE_STATUS = {
  running:             {tone:'running', label:'Running'},
  not_started:         {tone:'muted',   label:'Not started'},
  not_run:             {tone:'muted',   label:'Not run'},
  completed:           {tone:'success', label:'Complete'},
  no_usable_full_text: {tone:'muted',   label:'No usable full text'},
  not_eligible:        {tone:'muted',   label:'Not eligible'},
  found:               {tone:'success', label:'Findings saved'},
  abstained:           {tone:'neutral', label:'Nothing extracted'},
  failed:              {tone:'danger',  label:'Failed'},
  gap_found:           {tone:'success', label:'Provisional gap found'},
  no_gap:              {tone:'neutral', label:'No gap saved'},
};

export function stageStatus(stageKey, stage) {
  if (!stage?.status) return {tone:'muted', label:'Status unavailable'};
  if (stageKey === 'gaps' && stage.status === 'abstained') return {tone:'neutral', label:'No gap proposed'};
  return STAGE_STATUS[stage.status] || {tone:'muted', label:'Status unavailable'};
}

export const MISSING_STATUS_MESSAGE = "Blindspot couldn't read the saved status of this research. The backend may be outdated: restart it, then reload this page.";
export const MISSING_LIST_STATUS_MESSAGE = 'Outcomes are not available for saved research. The backend may be outdated: restart it, then reload this page.';

const STAGE_KEYS = ['preparation', 'evidence', 'findings', 'gaps'];

/** True only when the backend returned a complete, recognised job state. Never guess. */
export function isUsableWorkflow(workflow) {
  return Boolean(workflow && OUTCOMES[workflow.outcome] && workflow.stages
    && STAGE_KEYS.every(key => typeof workflow.stages[key]?.status === 'string' && STAGE_STATUS[workflow.stages[key].status]));
}

export function hasKnownOutcome(job) {
  return Boolean(job && OUTCOMES[job.outcome]);
}

export function authorNames(authors) {
  if (!Array.isArray(authors)) return [];
  return authors.map(a => typeof a === 'string' ? a : (a?.name || a?.display_name)).filter(Boolean);
}

/** First `limit` authors plus "et al."; the full list stays available for expansion. */
export function authorSummary(authors, limit = 3) {
  const names = authorNames(authors);
  if (!names.length) return {short: 'Authors not provided', all: [], hidden: 0};
  const hidden = Math.max(0, names.length - limit);
  return {short: names.slice(0, limit).join(', ') + (hidden ? ' et al.' : ''), all: names, hidden};
}

export function outcomeInfo(outcome) {
  return OUTCOMES[outcome] || {tone:'muted', label:'Status unavailable', headline:'Status unavailable'};
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function counts(workflow) {
  const discovered = workflow?.candidate_count ?? 0;
  const analyzed = workflow?.analysis_paper_ids?.length ?? 0;
  const supported = workflow?.supported_paper_count ?? 0;
  const gaps = workflow?.provisional_gap_count ?? 0;
  return {discovered, analyzed, supported, gaps};
}

function papersSentence({discovered, analyzed, supported}, {withSupported = true} = {}) {
  if (!discovered) return 'No papers have been discovered yet.';
  if (!analyzed) return `${plural(discovered, 'paper was', 'papers were')} discovered, but none could be analyzed.`;
  const base = `${plural(discovered, 'paper was', 'papers were')} discovered and ${analyzed} analyzed in full`;
  return withSupported ? `${base}; ${supported} of the ${plural(analyzed, 'analyzed paper')} ${supported === 1 || analyzed === 1 ? 'has' : 'have'} a supported finding.` : `${base}.`;
}

// Plain wording for why a stage stopped; the backend detail stays in Technical details.
function stageProblem(workflow) {
  const s = workflow?.stages || {};
  if (s.findings?.status === 'failed') return 'Extracting findings from the analyzed papers failed, so there were no findings to compare.';
  if (s.gaps?.status === 'failed') return 'The step that compares findings and proposes gaps failed, so its result could not be used.';
  if (s.preparation?.status === 'not_run') return 'Full-text preparation was not run for this job. No reason was recorded.';
  if (s.findings?.status === 'not_run') return 'Finding extraction was not run for this job. No reason was recorded.';
  if (s.findings?.status === 'abstained') return 'The analyzed text did not contain a statement that could be extracted as a source-backed finding.';
  if (s.gaps?.status === 'not_run') return 'Gap analysis has not run yet, although enough supported findings exist.';
  return null;
}

/** The single result summary shown at the top of a job. */
export function resultSummary(details) {
  const workflow = details?.workflow;
  const outcome = workflow?.outcome;
  const info = outcomeInfo(outcome);
  const c = counts(workflow);
  const papers = papersSentence(c);
  const legacy = workflow?.stages?.gaps?.status === 'not_eligible' && workflow?.claim_count > 0 && workflow?.assessment_count === 0;
  const text = {
    running: [papers, 'Results are not final until every stage below has finished.'],
    gap_found: [`${papers} Blindspot compared these findings and proposed ${plural(c.gaps, 'research gap')}.`,
      'Treat a proposed gap as a starting point for your own reading. It is based only on the papers analyzed here, and no follow-up search for existing work has been done, so it is not confirmed as new.'],
    abstained: [papers, "The findings analyzed in this run weren't enough to support one. This doesn't mean no gap exists in this research area."],
    failed: [`${papers} ${stageProblem(workflow) || 'A step failed.'}`,
      'No conclusion about research gaps can be drawn from this run. Saved work is kept, and failed steps are not retried automatically.'],
    not_started: ['Discovery and analysis have not run for this topic yet.', 'There are no results to interpret yet.'],
    no_usable_full_text: [papers, 'Findings and gaps need papers whose full text can be read page by page. Try a broader or differently worded topic.'],
    not_run: [`${papers} ${stageProblem(workflow) || 'A step was not run.'}`, 'No conclusion about research gaps can be drawn from this run.'],
    not_eligible: [legacy
      ? `${papersSentence(c, {withSupported:false})} Their findings were saved by an older version that did not run the automated support check, so gap analysis was not attempted.`
      : `${papers} Gap analysis needs supported findings from at least 2 different papers, so it was not attempted.`,
      "This is not a 'no gap' result: gaps were not looked for."],
    no_gap: [`${papers} The gap-analysis step finished without saving a gap.`, 'No reason was recorded.'],
  }[outcome] || ['The saved status of this job could not be read.', 'Reload the page to try again.'];
  return {outcome, tone: info.tone, label: info.label, headline: info.headline, happened: text[0], meaning: text[1], counts: c};
}

const ASSESSMENT = {
  supported:             {tone:'success', label:'Supported by the source'},
  partially_supported:   {tone:'neutral', label:'Partly supported'},
  contradicted:          {tone:'danger',  label:'Contradicted by the source'},
  insufficient_evidence: {tone:'muted',   label:'Not enough source text to judge'},
};

export function assessmentInfo(status) {
  return ASSESSMENT[status] || {tone:'muted', label:'Not checked by the automated assessment'};
}

/** Supporting and counterevidence references resolved against saved findings only. */
export function gapReferences(gap, claims = [], papers = []) {
  const resolve = (ref) => {
    const claim = claims.find(c => c.id === ref.claim_id);
    const evidence = claim?.evidence?.find(e => e.id === ref.evidence_id);
    const paper = papers.find(p => p.id === ref.paper_id);
    return {key:`${ref.role}-${ref.claim_id}-${ref.evidence_id}`, title: paper?.title || claim?.paper_title || 'Paper not available in this workspace',
      page: evidence?.page ?? null, quotation: evidence?.quotation || null, claim, ids: ref};
  };
  const refs = gap?.references || [];
  return {supporting: refs.filter(r => r.role === 'supporting').map(resolve), counter: refs.filter(r => r.role === 'counterevidence').map(resolve)};
}

// Topics created only by repository development scripts (scripts/run_phase_4b_3b_single_extraction.py,
// scripts/run_gap_detection.py). Exact templates, so ordinary research topics are never hidden.
const DEVELOPMENT_TOPICS = [/^Phase 4B\.3B controlled development extraction: /, /^Synthetic gap detection demonstration$/];

export function isDevelopmentJob(job) {
  return typeof job?.topic === 'string' && DEVELOPMENT_TOPICS.some(pattern => pattern.test(job.topic.trim()));
}

export function jobDisplayName(topic) {
  const clean = String(topic || '').replace(/\s+/g, ' ').trim();
  return clean ? clean[0].toUpperCase() + clean.slice(1) : 'Untitled research';
}

/** API timestamps are UTC without a zone designator; never parse them as local time. */
export function parseTimestamp(value) {
  if (!value) return null;
  const text = String(value);
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(text) ? text : `${text}Z`);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatDateTime(value, locale) {
  const date = parseTimestamp(value);
  if (!date) return 'Date unavailable';
  return date.toLocaleString(locale, {month:'short', day:'numeric', year:'numeric', hour:'numeric', minute:'2-digit'});
}
