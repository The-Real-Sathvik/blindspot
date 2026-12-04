import React, {useCallback, useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Menu, Plus, RefreshCw, ShieldCheck, X} from 'lucide-react';
import {request} from './api';
import {createWorkspace, jobPaths, resolveWorkspace, visibleBundle} from './workflow.js';
import {runNotice} from './thread-state.js';
import {EvidencePanel} from './thread-panel.jsx';
import {MISSING_LIST_STATUS_MESSAGE, MISSING_STATUS_MESSAGE, formatDateTime, hasKnownOutcome, isDevelopmentJob,
  isUsableWorkflow, jobDisplayName, outcomeInfo} from './research-summary.js';
import {defaultStage} from './research-messages.js';
import {DiscoveredList, FindingCard, FindingsIntro, GapStageBody, JobMeta, PaperCard, ResultSummary, StageCard, StageNote,
  StatusBadge, TechnicalDetails} from './research-workspace.jsx';
import './tokens.css';
import './app.css';

const WORKSPACE_KEY='blindspot.activeResearchJob';

function App() {
  const [jobs,setJobs]=useState([]), [jobsState,setJobsState]=useState('loading'), [selected,setSelected]=useState(null), [bundle,setBundle]=useState(null);
  const [topic,setTopic]=useState(''), [cloudResearchConsent,setCloudResearchConsent]=useState(false), [busy,setBusy]=useState('');
  const [error,setError]=useState(''), [notice,setNotice]=useState(''), [loadError,setLoadError]=useState('');
  const [expanded,setExpanded]=useState(null), [panel,setPanel]=useState(null), [sidebarOpen,setSidebarOpen]=useState(false);
  const [showDevelopment,setShowDevelopment]=useState(false);
  const activeId=useRef(null), sequence=useRef(0);
  const sidebarRef=useRef(null), menuRef=useRef(null);
  const closePanel=useCallback(()=>setPanel(null),[]);
  const loadJobs=useCallback(async()=>{
    setJobsState(previous=>previous==='ready'?'ready':'loading');
    try {const data=await request('/jobs?limit=100');setJobs(data);setJobsState('ready');return data;}
    catch(err){setJobsState('error');throw err;}
  },[]);
  const loadJob=useCallback(async(id)=>{
    const call=++sequence.current;
    setLoadError('');
    try {
      const [details,papers,docs,claims,gaps]=await Promise.all(jobPaths(id).map(path=>request(path)));
      if(activeId.current!==id || call!==sequence.current) return;
      setBundle({jobId:id,details,papers,docs,claims,gaps});
    } catch(err) {
      if(activeId.current===id && call===sequence.current) setLoadError(err.message);
    }
  },[]);
  function chooseJob(id) {
    activeId.current=id;sequence.current+=1;setBundle(null);setSelected(id);setExpanded(null);setPanel(null);setSidebarOpen(false);setError('');setNotice('');setLoadError('');
    try {if(id)localStorage.setItem(WORKSPACE_KEY,id);else localStorage.removeItem(WORKSPACE_KEY);} catch {/* Selection preference is optional. */}
    if(id && id===selected) loadJob(id);
    if(!id) requestAnimationFrame(()=>document.getElementById('research-topic')?.focus());
  }
  useEffect(()=>{let cancelled=false;loadJobs().then(data=>{if(cancelled)return;let saved=null;try{saved=localStorage.getItem(WORKSPACE_KEY);}catch{/* Optional preference. */}
    const initial=resolveWorkspace(data.filter(job=>!isDevelopmentJob(job) || job.id===saved),saved);if(initial){activeId.current=initial;setSelected(initial);}}).catch(()=>{});return()=>{cancelled=true;};},[loadJobs]);
  useEffect(()=>{if(selected)loadJob(selected);},[selected,loadJob]);
  useEffect(()=>{
    if(!sidebarOpen)return undefined;
    sidebarRef.current?.querySelector('button:not(:disabled)')?.focus();
    function key(event){
      if(event.key==='Escape'){event.preventDefault();setSidebarOpen(false);menuRef.current?.focus();return;}
      if(event.key!=='Tab')return;
      const items=[...(sidebarRef.current?.querySelectorAll('button:not(:disabled), input:not(:disabled)')||[])];
      if(!items.length)return;
      if(event.shiftKey&&document.activeElement===items[0]){event.preventDefault();items[items.length-1].focus();}
      if(!event.shiftKey&&document.activeElement===items[items.length-1]){event.preventDefault();items[0].focus();}
    }
    document.addEventListener('keydown',key);return()=>document.removeEventListener('keydown',key);
  },[sidebarOpen]);
  async function createJob(event){event.preventDefault();if(!topic.trim()||!cloudResearchConsent||busy)return;setBusy('create');setError('');setNotice('');try{const job=await createWorkspace(request,topic);activeId.current=job.id;setSelected(job.id);setTopic('');const run=await request(`/jobs/${encodeURIComponent(job.id)}/run`,{method:'POST',body:JSON.stringify({cloud_consent:true}),signal:AbortSignal.timeout(60000)});await Promise.all([loadJobs(),loadJob(job.id)]);setNotice(runNotice(run));}catch(err){setError(err.message);}finally{setCloudResearchConsent(false);setBusy('');}}

  const current=visibleBundle(bundle,selected);
  const papers=current?.papers||[], docs=current?.docs||[], claims=current?.claims||[], gaps=current?.gaps||[], details=current?.details;
  const workflow=details?.workflow;
  const statusUsable=isUsableWorkflow(workflow);
  const analyzedIds=new Set(workflow?.analysis_paper_ids||[]);
  const analyzed=papers.filter(p=>analyzedIds.has(p.id)), notAnalyzed=papers.filter(p=>!analyzedIds.has(p.id));
  const showStage=expanded ?? defaultStage(workflow);
  const developmentJobs=jobs.filter(isDevelopmentJob);
  const visibleJobs=jobs.filter(job=>showDevelopment || !isDevelopmentJob(job) || job.id===selected);
  const listOutcomesMissing=jobs.length>0 && !jobs.some(hasKnownOutcome);
  const reportHref=selected?`/api/jobs/${encodeURIComponent(selected)}/report.pdf`:'#';
  const passageDocs=docs.filter(d=>d.chunks?.length);
  function openPaper(id){setPanel({kind:'paper',paperId:id});}
  function openChunk(d,c,quotation){setPanel({kind:'chunk',paperId:d.paper_id,documentId:d.id,chunkId:c.id,quotation});}
  function openPassage(claim,evidence){const d=docs.find(doc=>(doc.chunks||[]).some(c=>c.id===evidence.chunk_id));const c=d?.chunks.find(x=>x.id===evidence.chunk_id);if(d&&c)openChunk(d,c,evidence.quotation);else setPanel({kind:'claim',claimId:claim.id});}
  function toggleStage(id){setExpanded(value => (value ?? defaultStage(workflow)) === id ? '' : id);}
  const stage=(key)=>workflow?.stages?.[key];

  return <div className="app-shell">
    {sidebarOpen && <button className="sidebar-backdrop" aria-label="Close saved research list" onClick={()=>setSidebarOpen(false)}/>}
    <aside ref={sidebarRef} className={`sidebar ${sidebarOpen?'mobile-open':''}`} aria-label="Saved research">
      <div className="sidebar-header"><div className="brand"><div className="brand-mark" aria-hidden="true"><span/><span/></div><strong>blindspot<span>.</span></strong></div></div>
      <div className="sidebar-actions"><button className="primary new-research" disabled={!!busy} onClick={()=>chooseJob(null)}><Plus size={16} aria-hidden="true"/> New research</button></div>
      <div className="side-label"><span>Saved research</span><span>{visibleJobs.length}</span></div>
      <nav className="workspace-list" aria-label="Saved research jobs">
        {listOutcomesMissing && <p className="side-notice" role="status">{MISSING_LIST_STATUS_MESSAGE}</p>}
        {jobsState==='loading' && !jobs.length ? <p className="side-empty" role="status">Loading saved research…</p>
          : jobsState==='error' && !jobs.length ? <div className="side-empty" role="alert"><p>Saved research could not be loaded. Make sure the local backend is running.</p><button className="secondary small-button" onClick={()=>loadJobs().catch(()=>{})}><RefreshCw size={14} aria-hidden="true"/> Try again</button></div>
          : visibleJobs.length ? visibleJobs.map(job=>{const outcome=outcomeInfo(job.outcome);return <button key={job.id} data-workspace-id={job.id} disabled={!!busy} className={`workspace-item ${selected===job.id?'active':''}`} aria-current={selected===job.id?'page':undefined} onClick={()=>chooseJob(job.id)}>
              <span className="workspace-name">{jobDisplayName(job.topic)}</span>
              <span className="workspace-meta"><span>{formatDateTime(job.created_at)}</span>{hasKnownOutcome(job) && <StatusBadge status={job.outcome} tone={outcome.tone} label={outcome.label} small/>}</span>
              {isDevelopmentJob(job) && <span className="workspace-dev">Development test job</span>}
            </button>;})
          : <p className="side-empty">No saved research yet. Start with a research question.</p>}
      </nav>
      <div className="sidebar-footer">
        {developmentJobs.length>0 && <label className="dev-toggle"><input type="checkbox" checked={showDevelopment} onChange={e=>setShowDevelopment(e.target.checked)}/> Show development test jobs ({developmentJobs.length})</label>}
        <div className="side-bottom"><ShieldCheck size={16} aria-hidden="true"/><span>Every finding links to its source page</span></div>
      </div>
    </aside>
    <main className="main">
      <header className="topbar">
        <div className="topbar-context">
          <button ref={menuRef} className="icon-button mobile-menu" aria-label="Open saved research list" aria-expanded={sidebarOpen} onClick={()=>setSidebarOpen(true)}><Menu size={22}/></button>
          <span className="topbar-brand" aria-hidden="true">blindspot<span>.</span></span>
          <span className="topbar-label">{!selected ? 'New research' : 'Research results'}</span>
        </div>
        <span className="local-status">Saved on this computer</span>
      </header>
      <div className="thread-layout"><div className="thread-scroll"><div className="thread-content">
        {error && <div className="alert error" role="alert"><span>{error}</span><button onClick={()=>setError('')} aria-label="Dismiss error"><X size={16}/></button></div>}
        {notice && <div className="alert" role="status"><span>{notice}</span><button onClick={()=>setNotice('')} aria-label="Dismiss notification"><X size={16}/></button></div>}
        {!selected ? <div className="thread-welcome"><div className="eyebrow"><span className="eyebrow-dot" aria-hidden="true"/> Your research, in focus</div><h1>Start with a question.</h1><p>Blindspot finds openly available papers on your topic, extracts source-backed findings, and checks whether they point to a research gap.</p><form className="research-box" onSubmit={createJob}><label htmlFor="research-topic">What would you like to explore?</label><textarea id="research-topic" value={topic} maxLength={4000} onChange={e=>setTopic(e.target.value)} placeholder="For example: deep learning for diabetic retinopathy screening" rows="4"/><label className="cloud-consent"><input type="checkbox" checked={cloudResearchConsent} onChange={e=>setCloudResearchConsent(e.target.checked)}/> I consent to short source passages being sent to Gemini (a cloud AI model) for a limited number of automatic analysis steps.</label><div className="compose-footer"><span>Results are saved on this computer.</span><button className="primary" disabled={!topic.trim()||!cloudResearchConsent||!!busy}><Plus size={16} aria-hidden="true"/> {busy==='create'?'Running research…':'Start research'}</button></div></form></div>
        : loadError && !current ? <div className="state-card" role="alert"><h2>This research could not be loaded</h2><p>{loadError} If the backend was updated recently, restart it, then try again.</p><button className="secondary" onClick={()=>loadJob(selected)}><RefreshCw size={16} aria-hidden="true"/> Try again</button></div>
        : !current ? <div className="state-card loading" role="status" aria-live="polite"><span className="spinner" aria-hidden="true"/><p>Loading saved research…</p></div>
        : <>
          <div className="thread-intro"><span className="mini-label">Research topic</span><h1>{jobDisplayName(details.topic)}</h1><JobMeta details={details}/></div>
          {!statusUsable ? <div className="state-card" role="alert"><h2>Results can't be shown yet</h2><p className="state-message">{MISSING_STATUS_MESSAGE}</p><button className="secondary" onClick={()=>loadJob(selected)}><RefreshCw size={16} aria-hidden="true"/> Reload status</button></div> : <>
          <ResultSummary details={details} reportHref={reportHref}/>
          <div className="thread-cards">
            <StageCard id="topic" number="01" title="Research topic" stage={null} summary={details.topic} open={showStage==='topic'} onToggle={toggleStage}>
              <p>{details.topic}</p>
              <TechnicalDetails><p>Job ID <code>{details.id}</code> · saved job status: {details.status}</p>{details.warnings?.map(w=><p key={w}>Message recorded by the last automatic run: {w}</p>)}</TechnicalDetails>
            </StageCard>
            <StageCard id="research" number="02" title="Paper discovery & full-text preparation" stage={stage('preparation')} open={showStage==='research'} onToggle={toggleStage}>
              <StageNote id="preparation" stage={stage('preparation')}/>
              <p className="explainer">Discovered papers matched your topic. Analyzed papers are the ones whose full text could be legally obtained and checked page by page; only these are used for findings and gaps.</p>
              <h4 className="list-heading">Analyzed papers ({analyzed.length})</h4>
              {analyzed.length ? <div className="paper-list">{analyzed.map(p=><PaperCard key={p.id} paper={p} claims={claims} onOpen={()=>openPaper(p.id)}/>)}</div> : <p className="muted">No paper was analyzed.</p>}
              <DiscoveredList papers={notAnalyzed} onOpen={openPaper}/>
              <TechnicalDetails><p>Recorded reason: {stage('preparation')?.detail}</p>{details.searches?.map((s,i)=><p key={i}>Search source {s.source}: {s.failed?'search failed':`${s.retrieved} records retrieved`}</p>)}</TechnicalDetails>
            </StageCard>
            <StageCard id="evidence" number="03" title="Evidence" stage={stage('evidence')} open={showStage==='evidence'} onToggle={toggleStage}>
              <StageNote id="evidence" stage={stage('evidence')}/>
              {passageDocs.length>0 && <p className="explainer">Passages are exact excerpts from each analyzed paper, linked to their PDF page. You don't need to read them; they are kept so every finding can be traced to its source.</p>}
              {passageDocs.length>0 && <div>{passageDocs.map(d=><div className="evidence-paper" key={d.id}><strong>{d.paper_title}</strong><span>{d.chunk_count ?? d.chunks.length} passages</span><button className="secondary" onClick={()=>openChunk(d,d.chunks[0])}>Read passages</button></div>)}</div>}
              {!passageDocs.length && stage('evidence')?.status==='completed' && <p className="muted">The saved passages could not be loaded for display. Reload the page to try again.</p>}
              <TechnicalDetails><p>Recorded reason: {stage('evidence')?.detail}</p></TechnicalDetails>
            </StageCard>
            <StageCard id="findings" number="04" title="Findings" stage={stage('findings')} open={showStage==='findings'} onToggle={toggleStage}>
              <StageNote id="findings" stage={stage('findings')}/>
              <FindingsIntro claims={claims}/>
              {claims.length>0 && <div className="finding-list">{claims.map(c=><FindingCard key={c.id} claim={c} onOpenPassage={openPassage}/>)}</div>}
              {!claims.length && stage('findings')?.status==='found' && <p className="muted">The saved findings could not be loaded for display. Reload the page to try again.</p>}
              <TechnicalDetails><p>Recorded reason: {stage('findings')?.detail}</p>{stage('findings')?.attempts && (()=>{const a=stage('findings').attempts;return <p>Extraction attempts: {a.accepted} accepted · {a.abstained} abstained · {a.failed} failed{a.failure_categories?.length?` (${a.failure_categories.join(', ')})`:''}. Failed attempts are not retried automatically.</p>;})()}</TechnicalDetails>
            </StageCard>
            <StageCard id="gaps" number="05" title="Research gaps" stage={stage('gaps')} open={showStage==='gaps'} onToggle={toggleStage}>
              <GapStageBody workflow={workflow} gaps={gaps} claims={claims} papers={papers} onOpenClaim={claim=>setPanel({kind:'claim',claimId:claim.id})}/>
            </StageCard>
          </div></>}
        </>}
      </div></div>
      <EvidencePanel panel={panel} close={closePanel} jobId={selected} papers={papers} docs={docs} claims={claims} readOnly busy={busy} setBusy={setBusy} processPaper={()=>{}} uploadPaper={()=>{}} refresh={()=>loadJob(selected)} openPanel={setPanel} openPaper={openPaper} onReviewClaims={closePanel}/>
      </div>
    </main>
  </div>;
}

createRoot(document.getElementById('root')).render(<App/>);
