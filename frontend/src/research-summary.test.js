import test from 'node:test';
import assert from 'node:assert/strict';
import {ABSTENTION_MESSAGE, assessmentInfo, authorSummary, formatDateTime, gapReferences, hasKnownOutcome, isDevelopmentJob, isUsableWorkflow, jobDisplayName,
  outcomeInfo, parseTimestamp, resultSummary, stageStatus} from './research-summary.js';
import {defaultStage, gapStageMessage, paperFindingStatus, stageNote} from './research-messages.js';

const st = (status, detail = 'Recorded backend reason.') => ({status, measure: 'm', detail});
const workflow = (outcome, stages, extra = {}) => ({outcome, candidate_count: 27, analysis_paper_ids: ['a', 'b'],
  supported_paper_count: 2, provisional_gap_count: 0, claim_count: 2, assessment_count: 2,
  stages: {preparation: st('completed'), evidence: st('completed'), findings: st('found'), gaps: st('gap_found'), ...stages}, ...extra});

test('abstention shows the exact required message in the result summary', () => {
  const s = resultSummary({workflow: workflow('abstained', {gaps: st('abstained')})});
  assert.equal(`${s.headline}. ${s.meaning}`, ABSTENTION_MESSAGE);
  assert.match(s.happened, /27 papers were discovered and 2 analyzed in full; 2 of the 2 analyzed papers have a supported finding/);
});

test('each outcome has its own headline, and failure/ineligibility are never worded as no gap', () => {
  const headlines = new Set();
  for (const outcome of ['running', 'gap_found', 'abstained', 'failed', 'not_started', 'no_usable_full_text', 'not_run', 'not_eligible', 'no_gap']) {
    headlines.add(outcomeInfo(outcome).headline);
  }
  assert.equal(headlines.size, 9);
  const failed = resultSummary({workflow: workflow('failed', {findings: st('failed'), gaps: st('not_eligible')}, {supported_paper_count: 0, provisional_gap_count: 0})});
  assert.match(failed.happened, /Extracting findings .* failed/);
  assert.doesNotMatch(`${failed.headline} ${failed.meaning}`, /no (supported )?research gap identified/i);
  const ineligible = resultSummary({workflow: workflow('not_eligible', {gaps: st('not_eligible')}, {supported_paper_count: 1})});
  assert.match(ineligible.meaning, /not a 'no gap' result/);
  assert.match(ineligible.happened, /at least 2 different papers/);
});

test('gap found summary says the gap is unconfirmed and no follow-up search was done', () => {
  const s = resultSummary({workflow: workflow('gap_found', {}, {provisional_gap_count: 1})});
  assert.match(s.happened, /proposed 1 research gap\./);
  assert.match(s.meaning, /no follow-up search .* not confirmed as new/);
});

test('older jobs without automated checks are explained as such', () => {
  const s = resultSummary({workflow: workflow('not_eligible', {gaps: st('not_eligible')}, {assessment_count: 0, supported_paper_count: 0, claim_count: 1})});
  assert.match(s.happened, /older version that did not run the automated support check/);
  assert.doesNotMatch(s.happened, /supported finding/);
});

test('stage statuses keep failed, not run, not eligible and abstained distinct', () => {
  const labels = ['failed', 'not_run', 'not_eligible', 'abstained'].map(status => stageStatus('findings', st(status)).label);
  assert.equal(new Set(labels).size, 4);
  assert.equal(stageStatus('gaps', st('abstained')).label, 'No gap proposed');
  assert.equal(stageStatus('gaps', st('gap_found')).label, 'Provisional gap found');
  assert.equal(stageStatus('gaps', undefined).label, 'Status unavailable');
});

test('gap stage messages differ for every non-success status', () => {
  const messages = ['abstained', 'failed', 'running', 'not_run', 'no_gap', 'not_eligible']
    .map(status => gapStageMessage(workflow('x', {gaps: st(status)}, {supported_paper_count: 1})));
  assert.equal(new Set(messages).size, messages.length);
  assert.match(gapStageMessage(workflow('x', {gaps: st('failed', "Agent 2's response was truncated at its output limit")})), /cut off/);
  assert.match(gapStageMessage(workflow('x', {findings: st('failed'), gaps: st('not_eligible')})), /finding extraction failed.*not a 'no gap' result/);
  assert.match(gapStageMessage(workflow('x', {gaps: st('not_eligible')}, {supported_paper_count: 1})), /1 of 2 analyzed papers has one/);
});

test('stage notes and default stage follow backend status only', () => {
  assert.match(stageNote('findings', st('failed')), /not retried automatically/);
  assert.equal(stageNote('findings', st('found')), null);
  assert.equal(defaultStage(workflow('gap_found', {})), 'gaps');
  assert.equal(defaultStage(workflow('failed', {findings: st('failed')})), 'findings');
  assert.equal(defaultStage(workflow('no_usable_full_text', {preparation: st('no_usable_full_text')})), 'research');
  assert.equal(defaultStage(undefined), 'topic');
});

test('paper finding status and assessment labels come from saved findings', () => {
  const claims = [{paper_id: 'a', automated_assessment_status: 'supported'}, {paper_id: 'b', automated_assessment_status: 'partially_supported'}, {paper_id: 'c'}];
  assert.equal(paperFindingStatus('a', claims).label, 'Has a supported finding');
  assert.equal(paperFindingStatus('b', claims).label, 'Finding saved, not supported');
  assert.equal(paperFindingStatus('c', claims).label, 'Finding saved, not checked');
  assert.equal(paperFindingStatus('d', claims).label, 'No finding saved');
  assert.equal(assessmentInfo('supported').label, 'Supported by the source');
  assert.equal(assessmentInfo(null).label, 'Not checked by the automated assessment');
});

test('gap references resolve only against saved findings and papers', () => {
  const claims = [{id: 'c1', paper_title: 'P1', evidence: [{id: 'e1', page: 4, quotation: 'Exact text.'}]}];
  const gap = {references: [{role: 'supporting', paper_id: 'p1', claim_id: 'c1', evidence_id: 'e1'},
    {role: 'counterevidence', paper_id: 'gone', claim_id: 'missing', evidence_id: 'x'}]};
  const refs = gapReferences(gap, claims, [{id: 'p1', title: 'Paper one'}]);
  assert.deepEqual([refs.supporting[0].title, refs.supporting[0].page, refs.supporting[0].quotation], ['Paper one', 4, 'Exact text.']);
  assert.deepEqual([refs.counter[0].title, refs.counter[0].page, refs.counter[0].quotation], ['Paper not available in this workspace', null, null]);
});

test('development jobs are identified only by the repository script topics', () => {
  assert.ok(isDevelopmentJob({topic: 'Phase 4B.3B controlled development extraction: covid-dataset-size'}));
  assert.ok(isDevelopmentJob({topic: 'Synthetic gap detection demonstration'}));
  assert.ok(!isDevelopmentJob({topic: 'Phase 4 trials of a vaccine'}));
  assert.ok(!isDevelopmentJob({topic: 'Synthetic data for privacy'}));
});

test('names and UTC timestamps are displayed readably', () => {
  assert.equal(jobDisplayName('  multi   rag in healthcare '), 'Multi rag in healthcare');
  assert.equal(jobDisplayName(''), 'Untitled research');
  assert.equal(parseTimestamp('2026-11-27T17:22:59').toISOString(), '2026-11-27T17:22:59.000Z');
  assert.equal(parseTimestamp('2026-11-27T17:22:59+05:30').toISOString(), '2026-11-27T11:52:59.000Z');
  assert.equal(formatDateTime(null), 'Date unavailable');
  assert.match(formatDateTime('2026-11-27T17:22:59', 'en-US'), /Nov 27, 2026/);
});

test('verb agreement for one analyzed paper', () => {
  const s = resultSummary({workflow: workflow('failed', {findings: st('failed'), gaps: st('not_eligible')}, {analysis_paper_ids: ['a'], supported_paper_count: 0})});
  assert.match(s.happened, /0 of the 1 analyzed paper has a supported finding/);
  assert.match(resultSummary({workflow: workflow('not_eligible', {gaps: st('not_eligible')}, {supported_paper_count: 0})}).happened, /0 of the 2 analyzed papers have/);
});

test('status is usable only when the backend returned a complete, recognised state', () => {
  assert.ok(isUsableWorkflow(workflow('gap_found', {})));
  assert.ok(!isUsableWorkflow(undefined));
  assert.ok(!isUsableWorkflow({stages: workflow('x', {}).stages}));                 // outdated backend: no outcome
  assert.ok(!isUsableWorkflow({...workflow('gap_found', {}), stages: {preparation: {processing: 'finished'}}})); // old stage shape
  assert.ok(!isUsableWorkflow(workflow('invented_outcome', {})));
  assert.ok(!isUsableWorkflow(workflow('gap_found', {gaps: st('invented_status')})));
  assert.ok(hasKnownOutcome({outcome: 'abstained'}) && !hasKnownOutcome({}) && !hasKnownOutcome({outcome: 'mystery'}));
});

test('authors are shortened to three with et al. and keep the full list', () => {
  const many = authorSummary([{name: 'A. One'}, 'B. Two', {display_name: 'C. Three'}, 'D. Four', 'E. Five']);
  assert.equal(many.short, 'A. One, B. Two, C. Three et al.');
  assert.equal(many.hidden, 2); assert.equal(many.all.length, 5);
  assert.deepEqual(authorSummary(['Solo']), {short: 'Solo', all: ['Solo'], hidden: 0});
  assert.equal(authorSummary(null).short, 'Authors not provided');
});
