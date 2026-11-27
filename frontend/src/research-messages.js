// Plain-English stage messages derived only from backend stage statuses.
// Recorded backend reasons stay available in each stage's Technical details.

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

const NOTES = {
  preparation: {
    running: 'Finding papers and preparing their full text…',
    not_started: 'Paper discovery has not run for this topic yet.',
    not_run: 'Papers were discovered, but full-text preparation was not run for this job. No reason was recorded.',
    no_usable_full_text: 'None of the discovered papers had full text that Blindspot could legally obtain and check page by page.',
  },
  evidence: {
    running: 'Preparing page-linked passages…',
    not_eligible: 'No paper was analyzed, so there are no passages.',
  },
  findings: {
    running: 'Extracting findings from the analyzed papers…',
    not_eligible: 'No paper was analyzed, so no findings could be extracted.',
    not_run: 'Finding extraction was not run for this job. No reason was recorded.',
    failed: 'Extracting findings failed, so no finding was saved. Failed attempts are not retried automatically.',
    abstained: 'The analyzed text did not contain a statement that could be extracted as a source-backed finding, so none was saved.',
  },
};

export function stageNote(stageKey, stage) {
  return NOTES[stageKey]?.[stage?.status] || null;
}

/** Message for the Research gaps stage; distinct for every non-success status. */
export function gapStageMessage(workflow) {
  const stages = workflow?.stages || {};
  const gaps = stages.gaps;
  const supported = workflow?.supported_paper_count ?? 0;
  const analyzed = workflow?.analysis_paper_ids?.length ?? 0;
  switch (gaps?.status) {
    case 'gap_found':
      return `Each gap below is provisional: it was proposed from the findings of the ${plural(analyzed, 'analyzed paper')} only.`;
    case 'abstained':
      return `The gap-analysis step compared the supported findings from ${plural(supported, 'paper')} and did not propose a gap. The result summary above explains what this means.`;
    case 'failed': {
      const why = /truncated/i.test(gaps.detail || '') ? 'its response was cut off before it was complete'
        : /malformed|unauthorized/i.test(gaps.detail || '') ? 'its response was not in the required form or cited sources it was not given'
        : 'it did not return a usable response';
      return `The gap-analysis step failed because ${why}. Nothing about research gaps can be concluded from this run, and it is not retried automatically.`;
    }
    case 'running':
      return 'Gap analysis has not finished yet.';
    case 'not_run':
      return 'Enough supported findings exist, but gap analysis has not run.';
    case 'no_gap':
      return 'The gap-analysis step finished without saving a gap. No reason was recorded.';
    case 'not_eligible': {
      const findings = stages.findings?.status;
      const because = findings === 'failed' ? 'finding extraction failed'
        : findings === 'not_run' ? 'finding extraction was not run'
        : findings === 'abstained' ? 'no finding could be extracted'
        : findings === 'not_eligible' ? 'no paper was analyzed'
        : (workflow?.claim_count > 0 && workflow?.assessment_count === 0) ? 'the findings were saved by an older version that did not run the automated support check'
        : `it needs supported findings from at least 2 different papers, and ${supported} of ${plural(analyzed, 'analyzed paper')} ${supported === 1 || analyzed === 1 ? 'has' : 'have'} one`;
      return `Gap analysis was not attempted because ${because}. This is not a 'no gap' result.`;
    }
    default:
      return null;
  }
}

/** Finding status of one analyzed paper, from saved findings only. */
export function paperFindingStatus(paperId, claims = []) {
  const own = claims.filter(c => c.paper_id === paperId);
  if (own.some(c => c.automated_assessment_status === 'supported')) return {status:'found', tone:'success', label:'Has a supported finding'};
  if (own.some(c => c.automated_assessment_status)) return {status:'assessment', tone:'neutral', label:'Finding saved, not supported'};
  if (own.length) return {status:'assessment', tone:'muted', label:'Finding saved, not checked'};
  return {status:'not_run', tone:'muted', label:'No finding saved'};
}

const DONE = new Set(['completed', 'found']);

/** Open the stage that explains the result: the first unfinished stage, otherwise Research gaps. */
export function defaultStage(workflow) {
  const stages = workflow?.stages;
  if (!stages) return 'topic';
  for (const [key, id] of [['preparation', 'research'], ['evidence', 'evidence'], ['findings', 'findings']]) {
    if (!DONE.has(stages[key]?.status)) return id;
  }
  return 'gaps';
}
