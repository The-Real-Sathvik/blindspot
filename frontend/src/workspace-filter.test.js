import test from 'node:test';
import assert from 'node:assert/strict';
import {ARCHIVE_KEY, neverStarted, readArchive, splitWorkspaces, toggleArchived, writeArchive} from './workspace-filter.js';

const job = (id, status, activity, extra = {}) => ({id, topic: id, status, activity, run_state: null, ...extra});
const empty = {searches: 0, papers: 0, model_runs: 0};

function memoryStorage(initial = {}) {
  const data = {...initial};
  return {data, getItem: key => (key in data ? data[key] : null), setItem: (key, value) => { data[key] = String(value); }, removeItem: key => { delete data[key]; }};
}

test('only pending jobs with no search and no papers count as never started', () => {
  assert.equal(neverStarted(job('a', 'pending', empty)), true);
  assert.equal(neverStarted(job('b', 'pending', {searches: 0, papers: 0, model_runs: 2})), true); // development runs, no literature
  assert.equal(neverStarted(job('c', 'pending', {searches: 0, papers: 10, model_runs: 0})), false);
  assert.equal(neverStarted(job('d', 'pending', {searches: 5, papers: 0, model_runs: 0})), false);
  assert.equal(neverStarted(job('e', 'completed', empty)), false); // completed outcomes, including no-gap, are never auto-hidden
  assert.equal(neverStarted(job('f', 'failed', empty)), false);    // failures stay visible
  assert.equal(neverStarted(job('g', 'pending', empty, {run_state: 'running'})), false);
  assert.equal(neverStarted(job('h', 'pending', undefined)), false); // older backend without counts: hide nothing
});

test('split keeps every job exactly once and never hides a just-created empty job', () => {
  const jobs = [job('done', 'completed', {searches: 5, papers: 20, model_runs: 9}), job('blank', 'pending', empty),
    job('fresh', 'pending', empty), job('mine', 'completed', {searches: 5, papers: 3, model_runs: 4})];
  const {active, hidden} = splitWorkspaces(jobs, ['mine'], 'fresh');
  assert.deepEqual(active.map(j => j.id), ['done', 'fresh']);
  assert.deepEqual(hidden.map(h => [h.job.id, h.reason]), [['blank', 'empty'], ['mine', 'archived']]);
  assert.equal(active.length + hidden.length, jobs.length);
});

test('archive is reversible and tolerant of bad storage', () => {
  const storage = memoryStorage();
  let ids = toggleArchived([], 'x');
  writeArchive(storage, ids);
  assert.deepEqual(readArchive(storage), ['x']);
  ids = toggleArchived(ids, 'x');
  writeArchive(storage, ids);
  assert.equal(ARCHIVE_KEY in storage.data, false);
  assert.deepEqual(readArchive(memoryStorage({[ARCHIVE_KEY]: '{not json'})), []);
  assert.deepEqual(readArchive(memoryStorage({[ARCHIVE_KEY]: '[1,"ok",null]'})), ['ok']);
  assert.deepEqual(readArchive(null), []);
});
