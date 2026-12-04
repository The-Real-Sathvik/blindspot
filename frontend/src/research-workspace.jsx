import React, {useState} from 'react';
import {ChevronDown, FileText} from 'lucide-react';
import {documentLabel} from './api';
import {SUPPORTED_MEANING, assessmentInfo, authorSummary, formatDateTime, gapReferences, resultSummary, stageStatus} from './research-summary.js';
import {gapStageMessage, paperFindingStatus, stageNote} from './research-messages.js';

// Icons differ per status (not only colour) so failed, not run, not eligible
// and abstained stay distinguishable without relying on colour.
const ICONS = {running:'…', completed:'✓', found:'✓', gap_found:'✓', failed:'!', not_run:'○', not_started:'○',
  not_eligible:'–', abstained:'∅', no_usable_full_text:'×', no_gap:'–'};

export function StatusBadge({status, tone, label, small = false}) {
  return <span className={`status-badge tone-${tone} status-${status || 'unknown'}${small ? ' small' : ''}`}>
    <span className="status-icon" aria-hidden="true">{ICONS[status] || '•'}</span>{label}</span>;
}

export function TechnicalDetails({children, summary = 'Technical details'}) {
  return <details className="technical"><summary>{summary}</summary><div className="technical-body">{children}</div></details>;
}

export function ResultSummary({details, reportHref}) {
  const summary = resultSummary(details);
  const c = summary.counts;
  return <section className={`result-summary tone-${summary.tone}`} aria-labelledby="result-headline">
    <div className="result-top">
      <StatusBadge status={summary.outcome === 'abstained' ? 'abstained' : summary.outcome} tone={summary.tone} label={summary.label}/>
      <a className="secondary report-link" href={reportHref}><FileText size={15} aria-hidden="true"/> View PDF report</a>
    </div>
    <h2 id="result-headline">{summary.headline}{summary.outcome === 'abstained' ? '.' : ''}</h2>
    <dl className="result-text">
      <div><dt>What happened</dt><dd>{summary.happened}</dd></div>
      <div><dt>What this means</dt><dd>{summary.meaning}</dd></div>
    </dl>
    <ul className="result-facts" aria-label="Research counts">
      <li><strong>{c.discovered}</strong><span>papers discovered</span></li>
      <li><strong>{c.analyzed}</strong><span>analyzed in full</span></li>
      <li><strong>{c.supported} of {c.analyzed}</strong><span>with a supported finding</span></li>
      <li><strong>{c.gaps}</strong><span>provisional {c.gaps === 1 ? 'gap' : 'gaps'}</span></li>
    </ul>
  </section>;
}

export function StageCard({id, number, title, stage, summary = stage?.measure, open, onToggle, children}) {
  const status = stageStatus(id, stage);
  return <section id={`stage-${id}`} className={`milestone stage-card${open ? ' open' : ''}`}>
    <h3 className="stage-heading">
      <button className="milestone-header" aria-expanded={open} aria-controls={`stage-body-${id}`} onClick={() => onToggle(id)}>
        <span className="milestone-number" aria-hidden="true">{number}</span>
        <span className="milestone-title"><strong>{title}</strong>{summary && <small title={summary}>{summary}</small>}</span>
        {stage && <StatusBadge status={stage.status} tone={status.tone} label={status.label} small/>}
        <ChevronDown size={16} aria-hidden="true"/>
      </button>
    </h3>
    {open && <div className="milestone-body" id={`stage-body-${id}`}>{children}</div>}
  </section>;
}

export function StageNote({id, stage}) {
  const note = stageNote(id, stage);
  if (!note) return null;
  return <p className={`stage-note tone-${stageStatus(id, stage).tone} status-${stage?.status}`}>{note}</p>;
}

export function PaperCard({paper, claims, onOpen}) {
  const finding = paperFindingStatus(paper.id, claims);
  const authors = authorSummary(paper.authors);
  const [showAll, setShowAll] = useState(false);
  return <article className="paper-card">
    <div className="paper-main">
      <button className="paper-title" onClick={onOpen}>{paper.title}</button>
      <p className="paper-authors">{showAll ? authors.all.join(', ') : authors.short}
        {authors.hidden > 0 && <button className="text-button" aria-expanded={showAll} onClick={() => setShowAll(value => !value)}>
          {showAll ? 'Show fewer' : `Show all ${authors.all.length} authors`}</button>}</p>
    </div>
    <div className="paper-side">
      <span>{paper.year || 'Year not provided'}</span>
      <StatusBadge status={finding.status} tone={finding.tone} label={finding.label} small/>
    </div>
  </article>;
}

export function FindingCard({claim, onOpenPassage}) {
  const assessment = assessmentInfo(claim.automated_assessment_status);
  const evidence = claim.evidence || [];
  const pages = [...new Set(evidence.map(e => e.page))].join(', ');
  return <article className="finding-card">
    <p className="finding-claim">{claim.statement}</p>
    <p className="finding-meta">{claim.paper_title}{pages ? ` · page ${pages}` : ''}</p>
    <StatusBadge status={claim.automated_assessment_status === 'supported' ? 'found' : 'assessment'} tone={assessment.tone} label={`Automated check: ${assessment.label}`} small/>
    <details className="source-details"><summary>Show source text</summary>
      {evidence.map(e => <div key={e.id} className="source-quote"><blockquote>{e.quotation}</blockquote>
        <p className="muted">Exact text from page {e.page}.</p>
        <button className="text-button" onClick={() => onOpenPassage(claim, e)}>Open the full passage</button></div>)}
      {claim.automated_assessment_rationale && <p><strong>Why the automated check gave this result:</strong> {claim.automated_assessment_rationale}</p>}
      {claim.automated_assessment_uncertainty && <p><strong>Uncertainty noted by the check:</strong> {claim.automated_assessment_uncertainty}</p>}
    </details>
    <TechnicalDetails><p>Finding ID <code>{claim.id}</code> · recorded category {claim.category?.replaceAll('_', ' ') || 'not recorded'}</p>
      {evidence.map(e => <p key={e.id}>Citation <code>{e.id}</code> · quotation check {e.quotation_status} · page-location check {e.location_status}</p>)}</TechnicalDetails>
  </article>;
}

function ReferenceList({items, empty, onOpenClaim}) {
  if (!items.length) return <p className="muted">{empty}</p>;
  return <ul className="reference-list">{items.map(item => <li key={item.key}>
    <p className="reference-title">{item.title}{item.page != null ? ` · page ${item.page}` : ''}</p>
    {item.quotation && <details className="source-details"><summary>Show source text</summary><blockquote>{item.quotation}</blockquote></details>}
    {item.claim && <button className="text-button" onClick={() => onOpenClaim(item.claim)}>Open the related finding</button>}
  </li>)}</ul>;
}

export function GapCard({gap, claims, papers, onOpenClaim}) {
  const refs = gapReferences(gap, claims, papers);
  const humanReviewed = gap.category !== 'automated_provisional';
  return <article className="gap-card">
    <div className="gap-labels"><span className="provisional-tag">Provisional</span>
      <span className="muted">{humanReviewed ? 'Saved through the human-review pathway' : 'Proposed automatically'}</span></div>
    <h4 className="gap-statement">{gap.statement}</h4>
    <dl className="gap-sections">
      <div><dt>Why it was proposed</dt><dd>{gap.explanation || 'No explanation was recorded.'}</dd></div>
      <div><dt>Supporting sources</dt><dd><ReferenceList items={refs.supporting} empty="No supporting sources were recorded." onOpenClaim={onOpenClaim}/></dd></div>
      <div><dt>Counterevidence</dt><dd><ReferenceList items={refs.counter}
        empty={humanReviewed && gap.counterevidence ? gap.counterevidence : 'No counterevidence was recorded for this gap.'} onOpenClaim={onOpenClaim}/></dd></div>
      <div><dt>Uncertainty</dt><dd>{gap.uncertainty || 'No uncertainty statement was recorded.'}</dd></div>
      <div><dt>Follow-up literature search</dt><dd>Not done. No search for existing work that might already address this gap was recorded; this version of Blindspot does not run one yet.</dd></div>
    </dl>
    <p className="gap-caveat">Provisional: based only on the papers analyzed in this run. It is not confirmed as new or unaddressed.</p>
    <TechnicalDetails><p>Gap ID <code>{gap.id}</code> · recorded status: {gap.validation_status || 'not recorded'}</p>
      {(gap.references || []).map((r, i) => <p key={i}>{r.role}: paper <code>{r.paper_id}</code> · finding <code>{r.claim_id}</code> · citation <code>{r.evidence_id}</code></p>)}</TechnicalDetails>
  </article>;
}

export function GapStageBody({workflow, gaps, claims, papers, onOpenClaim}) {
  const stage = workflow?.stages?.gaps;
  const message = gapStageMessage(workflow);
  return <>
    {message && <p className={`stage-note tone-${stageStatus('gaps', stage).tone} status-${stage?.status}`}>{message}</p>}
    {gaps.length > 0 && <div className="gap-list">{gaps.map(gap => <GapCard key={gap.id} gap={gap} claims={claims} papers={papers} onOpenClaim={onOpenClaim}/>)}</div>}
    {stage && <TechnicalDetails><p>{stage.measure}</p><p>Recorded reason: {stage.detail}</p></TechnicalDetails>}
  </>;
}

export function FindingsIntro({claims}) {
  if (!claims.length) return null;
  return <p className="explainer">{SUPPORTED_MEANING}</p>;
}

export function JobMeta({details}) {
  return <p className="muted">Started {formatDateTime(details.created_at)} · last updated {formatDateTime(details.updated_at)}</p>;
}

export function DiscoveredList({papers, onOpen}) {
  if (!papers.length) return null;
  return <details className="other-list"><summary>Discovered but not analyzed ({papers.length})</summary>
    <p className="muted">These papers matched the topic, but their full text could not be legally obtained or checked, so they were not used for findings or gaps.</p>
    {papers.map(p => <button key={p.id} className="paper-row" onClick={() => onOpen(p.id)}>
      <strong>{p.title}</strong><small>{authorSummary(p.authors).short} · {p.year || 'Year not provided'} · Full text: {documentLabel(p.document?.status)}</small></button>)}
  </details>;
}
