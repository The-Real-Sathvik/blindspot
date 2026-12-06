// Sidebar curation only. Nothing here changes, deletes or re-labels a research job: hidden jobs stay in the
// database, in the API and in every evaluation export. Manual archiving is a list of job ids in this browser's
// localStorage; clearing it (or pressing Restore) brings every job back.
export const ARCHIVE_KEY = 'blindspot.archivedWorkspaces';

export function readArchive(storage) {
  try {
    const value = JSON.parse(storage?.getItem(ARCHIVE_KEY) || '[]');
    return Array.isArray(value) ? value.filter(id => typeof id === 'string') : [];
  } catch {
    return [];
  }
}

export function writeArchive(storage, ids) {
  try {
    if (ids.length) storage?.setItem(ARCHIVE_KEY, JSON.stringify(ids));
    else storage?.removeItem(ARCHIVE_KEY);
  } catch { /* The archive is an optional view preference. */ }
}

export function toggleArchived(ids, id) {
  return ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id];
}

// A record with no research activity: never searched, no papers, not running. Requires the server's activity counts;
// without them (an older backend) nothing is hidden automatically.
export function neverStarted(job) {
  const activity = job?.activity;
  return Boolean(activity) && job.status === 'pending' && !job.run_state && activity.searches === 0 && activity.papers === 0;
}

export const HIDDEN_REASONS = {
  archived: 'Archived by you',
  empty: 'No literature search recorded',
};

// keepVisibleId: a job created in this session, which stays in Active before its first search is recorded.
export function splitWorkspaces(jobs, archived, keepVisibleId = null) {
  const active = [], hidden = [];
  for (const job of jobs) {
    const reason = archived.includes(job.id) ? 'archived' : (neverStarted(job) && job.id !== keepVisibleId ? 'empty' : null);
    if (reason) hidden.push({job, reason});
    else active.push(job);
  }
  return {active, hidden};
}
