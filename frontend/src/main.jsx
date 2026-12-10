import React, {useCallback, useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Archive, ArchiveRestore, ArrowRight, BookOpen, ChevronDown, FileText, Menu, Plus, Search, ShieldCheck, X} from 'lucide-react';
import {displayAuthors, documentLabel, request} from './api';
import {ProfileMenu} from './profile-menu.js';
import {createWorkspace, jobPaths, preferredPaperId, resolveWorkspace, visibleBundle} from './workflow.js';
import {alternativePreparationSummary, eligibleAlternatives} from './availability.js';
import {DONE_STATES, STATUS_MISSING_MESSAGE, milestones, parseTimestamp, runNotice, stateLabel, threadState, workflowUsable} from './thread-state.js';
import {EvidencePanel} from './thread-panel.jsx';
import {HIDDEN_REASONS, readArchive, splitWorkspaces, toggleArchived, writeArchive} from './workspace-filter.js';
import {preparationSummary} from './preparation-state.js';
import {PreparationRow} from './preparation-view.js';
import './styles.css';
import './workflow.css';
import './claim-controls.css';
import './thread.css';

const WORKSPACE_KEY='blindspot.activeResearchJob';

function App() {
  const [jobs,setJobs]=useState([]), [selected,setSelected]=useState(null), [bundle,setBundle]=useState(null);
  const [topic,setTopic]=useState(''), [cloudResearchConsent,setCloudResearchConsent]=useState(false), [paperId,setPaperId]=useState(null), [busy,setBusy]=useState('');
  const [error,setError]=useState(''), [notice,setNotice]=useState(''), [failures,setFailures]=useState({});
  const [preparation,setPreparation]=useState(null), [needsRefresh,setNeedsRefresh]=useState(false);
  const [expanded,setExpanded]=useState(null), [panel,setPanel]=useState(null), [sidebarOpen,setSidebarOpen]=useState(false), [localPanel,setLocalPanel]=useState(null), [gapConsent,setGapConsent]=useState(false);
  const [archived,setArchived]=useState(()=>readArchive(typeof localStorage==='undefined'?null:localStorage)), [workspaceView,setWorkspaceView]=useState('active'), [createdId,setCreatedId]=useState(null);
  const activeId=useRef(null), sequence=useRef(0);
  const sidebarRef=useRef(null), menuRef=useRef(null);
  const closePanel=useCallback(()=>setPanel(null),[]);
  const loadJobs=useCallback(async()=>{const data=await request('/jobs?limit=100');setJobs(data);return data;},[]);
  const loadJob=useCallback(async(id,{resetPaper=false}={})=>{
    const call=++sequence.current;
    const [details,papers,docs,claims,gaps,novelty]=await Promise.all([...jobPaths(id).map(path=>request(path)),request(`/jobs/${encodeURIComponent(id)}/gaps/novelty`)]);
    if(activeId.current!==id || call!==sequence.current) return;
    const noveltyByGap=Object.fromEntries(novelty.map(item=>[item.gap_id,item]));
    setBundle({jobId:id,details,papers,docs,claims,gaps:gaps.map(gap=>({...gap,novelty_challenge:noveltyByGap[gap.id]||null}))});
    setPaperId(previous=>!resetPaper && papers.some(p=>p.id===previous) ? previous : (papers.find(p=>p.included===true)?.id || preferredPaperId(papers) || papers[0]?.id || null));
  },[]);
  function chooseJob(id) {
    activeId.current=id;sequence.current+=1;setBundle(null);setSelected(id);setPaperId(null);setExpanded(null);setPanel(null);setSidebarOpen(false);setError('');setNotice('');setFailures({});setPreparation(null);setNeedsRefresh(false);
    try {if(id)localStorage.setItem(WORKSPACE_KEY,id);else localStorage.removeItem(WORKSPACE_KEY);} catch {/* Selection preference is optional. */}
    if(id && id===selected) loadJob(id).catch(err=>{if(activeId.current===id)setError(err.message);});
    if(!id) requestAnimationFrame(()=>document.getElementById('research-topic')?.focus());
  }
  useEffect(()=>{let cancelled=false;loadJobs().then(data=>{if(cancelled)return;let saved=null;try{saved=localStorage.getItem(WORKSPACE_KEY);}catch{/* Optional preference. */}const initial=resolveWorkspace(splitWorkspaces(data,archived).active,saved)||resolveWorkspace(data,saved);if(initial){activeId.current=initial;setSelected(initial);}}).catch(err=>{if(!cancelled)setError(err.message);});return()=>{cancelled=true;};},[loadJobs]);
  useEffect(()=>{if(selected)loadJob(selected).catch(err=>{if(activeId.current===selected)setError(err.message);});},[selected,loadJob]);
  useEffect(()=>{
    if (!selected || !(busy === 'create' || bundle?.details?.status === 'processing' || bundle?.details?.run_state === 'running')) return undefined;
    const timer=window.setInterval(()=>loadJob(selected).catch(()=>{}), 2000);
    return ()=>window.clearInterval(timer);
  },[selected,busy,bundle?.details?.status,bundle?.details?.run_state,loadJob]);
  useEffect(()=>{
    if(!sidebarOpen)return undefined;
    sidebarRef.current?.querySelector('button:not(:disabled)')?.focus();
    function key(event){
      if(event.key==='Escape'){event.preventDefault();setSidebarOpen(false);menuRef.current?.focus();return;}
      if(event.key!=='Tab')return;
      const items=[...(sidebarRef.current?.querySelectorAll('button:not(:disabled)')||[])];
      if(!items.length)return;
      if(event.shiftKey&&document.activeElement===items[0]){event.preventDefault();items[items.length-1].focus();}
      if(!event.shiftKey&&document.activeElement===items[items.length-1]){event.preventDefault();items[0].focus();}
    }
    document.addEventListener('keydown',key);return()=>document.removeEventListener('keydown',key);
  },[sidebarOpen]);
  async function createJob(event){event.preventDefault();if(!topic.trim()||!cloudResearchConsent||busy)return;setBusy('create');setError('');setNotice('');try{const job=await createWorkspace(request,topic);setCreatedId(job.id);activeId.current=job.id;setSelected(job.id);setTopic('');const run=await request(`/jobs/${encodeURIComponent(job.id)}/run`,{method:'POST',body:JSON.stringify({cloud_consent:true}),signal:AbortSignal.timeout(60000)});await Promise.all([loadJobs(),loadJob(job.id,{resetPaper:true})]);setNotice(runNotice(run));}catch(err){setError(err.message);}finally{setCloudResearchConsent(false);setBusy('');}}
  async function discover(){if(!selected||busy)return;const id=selected;setBusy('discover');setError('');setNotice('');setFailures(p=>({...p,papers:false}));try{const result=await request(`/jobs/${encodeURIComponent(id)}/discover`,{method:'POST'});await Promise.all([loadJobs(),loadJob(id,{resetPaper:true})]);if(activeId.current===id){setExpanded(null);setPreparation(null);setNotice(`Discovery returned ${result.retrieved} records and saved ${result.shortlisted} shortlisted papers.`);}}catch(err){if(activeId.current===id){setError(err.message);setFailures(p=>({...p,papers:true}));}}finally{setBusy('');}}
  async function processPaper(action){if(!selected||!paperId||busy)return;const id=selected,target=paperId;setBusy(action);setError('');setNotice('');setFailures(p=>({...p,evidence:false}));try{const result=await request(`/jobs/${encodeURIComponent(id)}/papers/${encodeURIComponent(target)}/${action}`,{method:'POST',signal:AbortSignal.timeout(60000)});await loadJob(id);if(activeId.current===id){if(['failed','unsupported','unavailable'].includes(result.status))setError(result.message);else setNotice(result.message);setExpanded(null);}}catch(err){if(activeId.current===id){setError(err.message);setFailures(p=>({...p,evidence:true}));if(err.code==='local_api_timeout')setNeedsRefresh(true);}}finally{setBusy('');}}
  async function uploadPaper(file){if(!selected||!paperId||busy)return;const id=selected,target=paperId;setBusy('upload');setError('');setNotice('');try{const result=await request(`/jobs/${encodeURIComponent(id)}/papers/${encodeURIComponent(target)}/upload`,{method:'POST',headers:{'Content-Type':'application/pdf'},body:file,signal:AbortSignal.timeout(60000)});await loadJob(id);if(activeId.current===id)setNotice(result.reused?'Existing PDF reused.':'PDF saved. Review its association before cloud analysis.');}catch(err){if(activeId.current===id)setError(err.message);}finally{setBusy('');}}
  async function prepareShortlist(){if(!selected||busy||needsRefresh)return;const id=selected;setBusy('prepare');setError('');setNotice('');setPreparation(null);setFailures(p=>({...p,evidence:false}));try{const result=await request(`/jobs/${encodeURIComponent(id)}/prepare-shortlist`,{method:'POST',signal:AbortSignal.timeout(60000)});await loadJob(id,{resetPaper:true});if(activeId.current===id){setPreparation(result);setExpanded('fulltext');setNotice('Preparation finished. Review the results below.');}}catch(err){if(activeId.current===id){setError(err.message);setFailures(p=>({...p,evidence:true}));if(err.message.includes('timed out'))setNeedsRefresh(true);}}finally{setBusy('');}}
  async function refreshPreparation(){if(!selected||busy)return;setBusy('refresh');setError('');try{await loadJob(selected);setNeedsRefresh(false);setFailures(p=>({...p,evidence:false}));setNotice('Status refreshed. The server prevents overlapping processing.');}catch(err){setError(err.message);}finally{setBusy('');}}
  async function detectGaps(){if(!selected||busy||!gapConsent)return;const id=selected;setBusy('gaps');setError('');setNotice('');try{const result=await request(`/jobs/${encodeURIComponent(id)}/gaps/detect`,{method:'POST',body:JSON.stringify({cloud_consent:true})});await loadJob(id);if(activeId.current===id)setNotice(result.status==='candidates'?`Saved ${result.accepted_count} provisional gap candidate${result.accepted_count===1?'':'s'}.`:'Gap detection abstained; no candidate was saved.');}catch(err){if(activeId.current===id)setError(err.message);}finally{setGapConsent(false);setBusy('');}}
  const workspaces=splitWorkspaces(jobs,archived,createdId);
  const listed=workspaceView==='active'?workspaces.active.map(job=>({job,reason:null})):workspaces.hidden;
  function archiveJob(id){const next=toggleArchived(archived,id);setArchived(next);writeArchive(typeof localStorage==='undefined'?null:localStorage,next);}
  const current=visibleBundle(bundle,selected);
  const papers=current?.papers||[], docs=current?.docs||[], claims=current?.claims||[], gaps=current?.gaps||[], details=current?.details;
  const flow=threadState(current,{busy,failures,needsRefresh});
  // Stage labels come only from the backend; without a usable status none are shown.
  const statusUsable=workflowUsable(details?.workflow), states=statusUsable?flow.states:{};
  const showStage=expanded ?? flow.active;
  const shortlist=papers.filter(p=>p.included===true), other=papers.filter(p=>p.included!==true), alternatives=eligibleAlternatives(papers);
  const preparationCounts=preparationSummary(shortlist);
  const alternativePreparation=alternativePreparationSummary(papers);
  const totalEvidenceReady=preparationCounts.ready+alternativePreparation.evidenceReady;
  const allChunks=docs.flatMap(d=>(d.chunks||[]).map(c=>({document:d,chunk:c})));
  const funnel=details?.workflow?.selection_funnel;
  const reportKind=details?.workflow?.report_kind || null;
  const reportReady=reportKind === 'research' || reportKind === 'limitations';
  const reportLimitations=reportKind === 'limitations';
  const reportFilename=details?.workflow?.report_filename || undefined;
  const reportReason=details?.workflow?.report_reason || 'Report available after analysis completes.';
  function openPaper(id){setPaperId(id);setPanel({kind:'paper',paperId:id});}
  function openChunk(d,c){setPaperId(d.paper_id);setPanel({kind:'chunk',paperId:d.paper_id,documentId:d.id,chunkId:c.id});}
  function showMilestone(id){setExpanded(id);requestAnimationFrame(()=>document.getElementById(`stage-${id}`)?.scrollIntoView({block:'nearest',behavior:'smooth'}));}
  function toggleMilestone(id){setExpanded(current => (current ?? flow.active) === id ? '' : id);}
  function nextAction(){switch(flow.action.kind){case'discover':discover();break;case'new':chooseJob(null);break;case'prepare':prepareShortlist();break;case'refresh':refreshPreparation();break;case'detect_gaps':showMilestone('gaps');break;case'review_papers':showMilestone('papers');if(paperId)openPaper(paperId);break;case'review_options':showMilestone('fulltext');if(paperId)openPaper(paperId);break;case'review_failure':showMilestone('fulltext');if(flow.action.paperId)openPaper(flow.action.paperId);break;case'review_alternative':showMilestone('fulltext');if(flow.alternatives?.[0])openPaper(flow.alternatives[0].id);break;case'inspect_evidence':{const item=flow.usable?.[0]||flow.chunks?.[0];if(item)openChunk(item.document,item.chunk);break;}case'review_claims':if(claims[0])setPanel({kind:'claim',claimId:claims[0].id});break;default:document.getElementById('research-topic')?.focus();}}
  return <div className="app-shell thread-shell">
    {sidebarOpen && <button className="sidebar-backdrop" aria-label="Close workspaces" onClick={()=>setSidebarOpen(false)}/>}
    <aside ref={sidebarRef} className={`sidebar workflow-sidebar thread-sidebar ${sidebarOpen?'mobile-open':''}`} aria-label="Workspaces">
      <div className="brand"><div className="brand-mark"><span/><span/></div><div><strong>blindspot<span>.</span></strong><small>RESEARCH WORKSPACE</small></div></div>
      <button className="new-research" disabled={!!busy} onClick={()=>chooseJob(null)}><Plus size={16}/> New research</button>
      <div className="side-label workspace-label">WORKSPACES <span>{jobs.length}</span></div>
      <div className="workspace-views" role="group" aria-label="Workspace list">
        <button type="button" aria-pressed={workspaceView==='active'} onClick={()=>setWorkspaceView('active')}>Active <span>{workspaces.active.length}</span></button>
        <button type="button" aria-pressed={workspaceView==='archived'} onClick={()=>setWorkspaceView('archived')}>Archived <span>{workspaces.hidden.length}</span></button>
      </div>
      <nav className="workspace-list" aria-label={workspaceView==='active'?'Active research jobs':'Archived research jobs'}>{listed.length?listed.map(({job,reason})=><div key={job.id} className="workspace-row"><button data-workspace-id={job.id} disabled={!!busy} className={`workspace-item ${selected===job.id?'active':''}`} aria-current={selected===job.id?'page':undefined} onClick={()=>chooseJob(job.id)}><BookOpen size={15}/><span>{job.topic}<small>{formatDate(job.created_at)}{reason?` · ${HIDDEN_REASONS[reason]}`:''}</small></span></button>{reason!=='empty' && <button type="button" className="workspace-archive" disabled={!!busy} aria-label={`${reason==='archived'?'Restore':'Archive'} workspace: ${job.topic}`} title={reason==='archived'?'Restore to active':'Archive (hide from the active list; nothing is deleted)'} onClick={()=>archiveJob(job.id)}>{reason==='archived'?<ArchiveRestore size={14}/>:<Archive size={14}/>}</button>}</div>):<p className="side-empty">{workspaceView==='active'?(jobs.length?'All workspaces are archived.':'No workspaces yet. Start with a research idea.'):'Nothing archived. Archived workspaces are only hidden; nothing is deleted.'}</p>}</nav>
      <div className="side-bottom"><ShieldCheck size={16}/><div><strong>Evidence first</strong><span>Built for careful research</span></div></div>
    </aside>
    <main className="main thread-main"><header className="topbar thread-topbar"><div className="thread-heading"><button ref={menuRef} className="icon-button mobile-menu" aria-label="Open workspaces" aria-expanded={sidebarOpen} onClick={()=>setSidebarOpen(true)}><Menu size={20}/></button><div><span>WORKSPACE</span><strong title={details?.topic||'New research'}>{details?.topic||(selected?'Loading workspace…':'New research')}</strong></div></div><div className="top-right"><span className="local-status">Local workspace</span><ProfileMenu onChoose={setLocalPanel}/></div></header>
      <div className={`thread-layout ${panel?'has-panel':''}`}><div className="thread-scroll"><div className="thread-content">
        {error && <div className="alert error" role="alert"><span>{error}</span><button onClick={()=>setError('')} aria-label="Dismiss error"><X size={16}/></button></div>}
        {notice && <div className="alert" role="status"><span>{notice}</span><button onClick={()=>setNotice('')} aria-label="Dismiss notification"><X size={16}/></button></div>}
        {localPanel && <div className="local-info"><button className="local-info-close" onClick={()=>setLocalPanel(null)} aria-label="Close"><X size={16}/></button><h2>{localPanel==='profile'?'Local workspace':'Current setup'}</h2><p>{localPanel==='profile'?'This single-user application has no signed-in account.':'Research records are stored locally. Cloud extraction requires explicit consent each time.'}</p></div>}
        {!selected ? <div className="thread-welcome"><div className="eyebrow"><span className="eyebrow-dot"/> YOUR RESEARCH, IN FOCUS</div><h1>Start with a question.</h1><p>Find papers, examine their sources, and follow the evidence.</p><form className="research-box" onSubmit={createJob}><label htmlFor="research-topic">What would you like to explore?</label><textarea id="research-topic" value={topic} maxLength={4000} onChange={e=>setTopic(e.target.value)} placeholder="Describe your research idea…" rows="4"/><label className="cloud-consent"><input type="checkbox" checked={cloudResearchConsent} onChange={e=>setCloudResearchConsent(e.target.checked)}/> I consent to source evidence being sent to Gemini for bounded automatic claim extraction.</label><div className="compose-footer"><span>Creates a local research workspace.</span><button className="primary" disabled={!topic.trim()||!cloudResearchConsent||!!busy}><Plus size={15}/> Create workspace</button></div></form></div> : !current ? <div role="status" className="workspace-loading">{error?'The workspace could not be loaded. Select it again to retry.':'Loading research workspace…'}</div> : <>
          <div className="thread-intro"><span className="mini-label">RESEARCH THREAD</span><h1>{details.topic}</h1>
            {details.workflow?.progress && <div className={`research-progress ${details.workflow.progress.state}`} role="status"><span className="progress-dot"/>{details.workflow.progress.message}</div>}
            {statusUsable ? <div className="research-metrics" aria-label="Saved research progress">
              <span><strong>{details.workflow.analysis_paper_ids.length}</strong> analyzed papers</span>
              <span><strong>{details.workflow.evidence_chunk_count}</strong> evidence passages</span>
              <span><strong>{details.workflow.claim_count}</strong> {details.workflow.claim_count===1?'claim':'claims'} · <strong>{details.workflow.assessment_count}</strong> assessed</span>
              <span><strong>{details.workflow.supported_paper_count}</strong> {details.workflow.supported_paper_count===1?'paper':'papers'} supported</span>
              <span><strong>{details.workflow.provisional_gap_count}</strong> provisional gaps</span>
            </div> : <p className="warning status-missing" role="alert">{STATUS_MISSING_MESSAGE}</p>}
          </div>
          <nav className="journey-tracker" aria-label="Research progress">{milestones.map((m,i)=><button key={m.id} onClick={()=>showMilestone(m.id)} aria-current={showStage===m.id?'step':undefined}><span className={`tracker-dot ${states[m.id]||''}`}>{DONE_STATES.includes(states[m.id])?'✓':i+1}</span><span>{m.label}{states[m.id] && <small>{labelState(states[m.id])}</small>}</span></button>)}</nav>
          <div className="thread-cards">
            <Milestone id="topic" number="01" title="Research topic" summary={details.topic} state={states.topic} open={showStage==='topic'} onToggle={toggleMilestone}><p>{details.topic}</p><p className="muted">Created {formatDate(details.created_at)} · {papers.length} saved papers</p>{details.warnings?.map(w=><p className="warning" key={w}>Recorded at the last automatic run: {w}</p>)}</Milestone>
            <Milestone id="research" number="02" title="Paper discovery & full-text preparation" summary={details.workflow?.stages?.preparation?.measure || `${papers.length} candidates discovered`} state={states.research} open={showStage==='research'} onToggle={toggleMilestone}>
              {details.workflow?.stages?.preparation?.detail && <p>{details.workflow.stages.preparation.detail}</p>}<div className="milestone-toolbar"><p><strong>{flow.analysis.length}</strong> verified analysis-ready papers from <strong>{papers.length}</strong> candidates</p><span className="muted">Discovery and legal source preparation run automatically.</span></div>
              {funnel && <><div className="selection-funnel" aria-label="Paper selection summary"><span><strong>{funnel.discovered}</strong> discovered</span><span><strong>{funnel.screened}</strong> screened</span><span><strong>{funnel.eligible_for_full_text}</strong> eligible for full text</span><span><strong>{funnel.attempted_downloads ?? 0}</strong> download attempts</span><span><strong>{funnel.successfully_prepared}</strong> prepared</span><span><strong>{funnel.finalized_for_analysis}</strong> finalized</span><span><strong>{funnel.actually_analyzed}</strong> analyzed</span></div>{((funnel.remaining_unattempted_eligible ?? 0)>0 || Object.keys(funnel.rejection_reasons||{}).length>0) && <details className="advanced"><summary>Source coverage details</summary>{(funnel.remaining_unattempted_eligible ?? 0)>0 && <p>{funnel.remaining_unattempted_eligible} policy-approved candidate{funnel.remaining_unattempted_eligible===1?' remains':'s remain'} unattempted within the recorded run.</p>}{Object.entries(funnel.rejection_reasons||{}).map(([reason,count])=><p key={reason}>{count} candidate{count===1?'':'s'}: {reason.replaceAll('_',' ')}</p>)}</details>}</>}
              {flow.analysis.length?flow.analysis.map(p=><PaperRow key={p.id} paper={p} onClick={()=>openPaper(p.id)}/>):<p className="thread-empty">No source-verified full text was prepared; this limitation is retained in the report.</p>}
              {other.length>0 && <details className="other-list"><summary>Other discovered papers ({other.length})</summary><p className="muted">These candidates were not finalized for analysis. Each recorded reason is shown below.</p>{other.map(p=><PaperRow key={p.id} paper={p} onClick={()=>openPaper(p.id)}/>)}</details>}
              {details.searches?.length>0 && <details className="advanced"><summary>Search activity</summary>{details.searches.map((s,i)=><p key={i}>{s.source}: {s.failed?'Search failed':`${s.retrieved} records retrieved`}</p>)}</details>}
            </Milestone>
            <div hidden><Milestone id="legacy-fulltext" number="03" title="Full-text preparation" summary="" state="not_started" open={false} onToggle={()=>{}}>
              {!papers.length?<p className="thread-empty">Automatic discovery has not yet saved papers for this job.</p>:<><p><strong>{totalEvidenceReady}</strong> evidence-ready paper{totalEvidenceReady===1?'':'s'} available for this research job.</p><div className="preparation-counts" aria-label="Shortlist preparation summary"><span><strong>{preparationCounts.ready}</strong> shortlisted evidence ready</span><span><strong>{preparationCounts.processing}</strong> shortlisted awaiting processing</span><span><strong>{preparationCounts.needs_pdf}</strong> shortlisted papers lack supported PDFs</span>{preparationCounts.failed>0 && <span><strong>{preparationCounts.failed}</strong> shortlisted acquisition failed</span>}{preparationCounts.unknown>0 && <span><strong>{preparationCounts.unknown}</strong> shortlist status unavailable</span>}</div>{shortlist.map(p=><PreparationRow key={p.id} paper={p} onInspect={()=>openPaper(p.id)}/>)}<p className="muted">The original shortlist is preserved. Its missing-PDF count does not prevent evidence recovery from job-associated alternatives.</p>{alternativePreparation.evidenceReady>0 && <p className="muted">Automatic recovery prepared evidence from {alternativePreparation.evidenceReady} job-associated alternative source{alternativePreparation.evidenceReady===1?'':'s'}. This does not establish scientific verification or research gaps.</p>}{(alternativePreparation.failed>0||preparationCounts.failed>0) && <details className="advanced"><summary>Technical details: {alternativePreparation.failed+preparationCounts.failed} recorded acquisition failure{alternativePreparation.failed+preparationCounts.failed===1?'':'s'}</summary><p>Failures are preserved per paper and are not retried automatically. Inspect a paper for its sanitized source state.</p></details>}{alternatives.length>0 && <details className="other-list"><summary>Eligible alternatives ({alternatives.length})</summary>{alternatives.map(p=><PreparationRow key={p.id} paper={p} onInspect={()=>openPaper(p.id)}/>)}</details>}</>}
            </Milestone></div>
            <Milestone id="evidence" number="03" title="Evidence" summary={details.workflow?.stages?.evidence?.measure || (allChunks.length?`${docs.reduce((n,d)=>n+(d.chunk_count ?? d.chunks?.length ?? 0),0)} saved passages available`:'No finalized evidence')} state={states.evidence} open={showStage==='evidence'} onToggle={toggleMilestone}>
              {allChunks.length?<><p className="stage-introduction">These are page-linked passages extracted from the analyzed papers. They are source material; not every passage was used for a finding.</p>{docs.filter(d=>d.chunks?.length).map(d=><div className="evidence-paper" key={d.id}><strong>{d.paper_title}</strong><span>{d.chunk_count ?? d.chunks.length} stored passage{(d.chunk_count ?? d.chunks.length)===1?'':'s'}{(d.chunk_count ?? d.chunks.length) > d.chunks.length ? ` (first ${d.chunks.length} available here)` : ''}</span><button className="secondary" onClick={()=>openChunk(d,d.chunks[0])}>Browse paper passages</button></div>)}</>:<p className="thread-empty">Automatic source preparation has not produced page-linked evidence yet.</p>}
            </Milestone>
            <Milestone id="findings" number="04" title="Findings" summary={details.workflow?.stages?.findings?.measure || (claims.length?`${claims.length} saved ${claims.length===1?'claim':'claims'}`:'Automatic analysis has not produced findings')} state={states.findings} open={showStage==='findings'} onToggle={toggleMilestone}>
              <p className={claims.length?undefined:'thread-empty'}>{details.workflow?.stages?.findings?.detail || (claims.length ? '' : 'No source-grounded findings were saved.')}</p>
              {claims.map(c=><button key={c.id} className="finding-row" onClick={()=>setPanel({kind:'claim',claimId:c.id})}><strong>{c.statement}</strong><span>{c.paper_title}{c.evidence?.[0]?.page ? ` · PDF page ${c.evidence[0].page}` : ''}</span><span>{assessmentLabel(c.automated_assessment_status)}</span><em>View cited evidence</em></button>)}
              {claims.length>0 && <details className="advanced methodology-note"><summary>How findings are checked</summary><p>Blindspot verifies that each cited excerpt belongs to the saved paper. An AI assessment, when present, is a separate automated interpretation and is not human review.</p></details>}
              <AttemptDetails attempts={details.workflow?.stages?.findings?.attempts}/>
            </Milestone>
            <Milestone id="gaps" number="05" title="Research gaps" summary={details.workflow?.stages?.gaps?.measure || (gaps.length?`${gaps.length} provisional ${gaps.length===1?'gap':'gaps'} saved`:'No provisional gap is saved')} state={states.gaps} open={showStage==='gaps'} onToggle={toggleMilestone}>
              {gaps.length?gaps.map(g=><button className="finding-row gap-row" key={g.id} onClick={()=>setPanel({kind:'gap',gap:g})}><strong>{g.statement}</strong>{g.explanation && <span>{g.explanation}</span>}<span>Provisional — Not globally validated</span>{g.novelty_challenge&&<span>Prior-work challenge: {g.novelty_challenge.outcome.replaceAll('_',' ')} · {g.novelty_challenge.search_status} metadata search</span>}<em>Why was this gap proposed?</em></button>):<div className="panel-note"><p>{details.workflow?.stages?.gaps?.detail || 'No provisional research gap is saved.'}</p></div>}
              <p className="muted">A provisional gap is a research question from the analyzed papers. It is not a confirmed novel discovery.</p>
              {reportReady ? <a className="secondary thread-action" href={`/api/jobs/${encodeURIComponent(selected)}/report.pdf?download=1`} download={reportFilename}>{reportLimitations?'Export limitations report':'Export PDF report'}</a> : <span className="report-unavailable" aria-disabled="true">{reportReason}</span>}
            </Milestone>
          </div>
        </>}
      </div>{current && <div className="next-action"><div><span className="mini-label">REPORT</span><p>{reportLimitations?'The run ended without page-linked evidence. A Research Limitations Report explains what was searched and why no findings or gaps were established.':reportReady?'The report contains the saved analysis outcome and its limitations.':reportReason}</p></div>{reportReady?<a className="primary" href={`/api/jobs/${encodeURIComponent(selected)}/report.pdf`} target="_blank" rel="noreferrer">View PDF<ArrowRight size={15}/></a>:<span className="primary disabled" aria-disabled="true">View PDF</span>}</div>}</div>
      <EvidencePanel panel={panel} close={closePanel} jobId={selected} papers={papers} docs={docs} claims={claims} readOnly busy={busy} setBusy={setBusy} processPaper={processPaper} uploadPaper={uploadPaper} refresh={()=>loadJob(selected)} openPanel={setPanel} openPaper={openPaper} onReviewClaims={()=>{closePanel();showMilestone('findings');}}/>
      </div>
    </main>
  </div>;
}

function Milestone({id,number,title,summary,state,open,onToggle,children}) {return <section id={`stage-${id}`} className={`milestone ${open?'open':''}`}><button className="milestone-header" aria-expanded={open} onClick={()=>onToggle(id)}><span className="milestone-number">{number}</span><span className="milestone-title"><strong>{title}</strong><small>{summary}</small></span>{state && <span className={`milestone-state ${state}`}>{labelState(state)}</span>}<ChevronDown size={16}/></button>{open && <div className="milestone-body">{children}</div>}</section>;}
function PaperRow({paper,onClick}) {return <button className="paper-row" onClick={onClick}><span><strong>{paper.title}</strong><small>{displayAuthors(paper.authors)} · {paper.year||'Year not provided'} · {paper.source}</small><small>Full text: {documentLabel(paper.document?.status)}</small>{!paper.analysis_selected && <small>Not analyzed: {paper.analysis_reason || 'Reason not recorded.'}</small>}</span><ArrowRight size={15}/></button>;}
function AttemptDetails({attempts:a}) {if(!a || a.accepted+a.abstained+a.failed===0)return null;return <details className="advanced"><summary>Technical details: claim-extraction attempts</summary><p>{a.accepted} accepted · {a.abstained} abstained · {a.failed} failed{a.failure_categories?.length?` (${a.failure_categories.join(', ')})`:''}. Failed attempts are not retried automatically.</p></details>;}
function assessmentLabel(status) {return ({supported:'AI-assessed: Supported', partially_supported:'AI-assessed: Partially supported', contradicted:'AI-assessed: Contradicted', insufficient_evidence:'AI-assessed: Insufficient evidence'})[status] || 'Not assessed';}
const labelState=stateLabel;
function formatDate(value){const date=parseTimestamp(value);return !date?'Date unavailable':date.toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'});}

createRoot(document.getElementById('root')).render(<App/>);
