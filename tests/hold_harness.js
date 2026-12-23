// Runs the script embedded in hold.yml against a fake GitHub. Usage: node hold_harness.js <script.js> <scenario.json>
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const sc = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const out = { failed: null, notices: [], outputs: {}, calls: {} };
const count = n => { out.calls[n] = (out.calls[n] || 0) + 1; };
const core = { setOutput: (k, v) => (out.outputs[k] = v), setFailed: m => (out.failed = m), notice: m => out.notices.push(m), warning: () => {} };
const listForRepo = async () => { throw new Error('use paginate'); };
const listEvents = async () => { throw new Error('use paginate'); };
const github = {
  paginate: async (fn, p) => {
    if (fn === listForRepo) { count('listIssues'); return (sc.issues || []).filter(i => i.state === p.state); }
    if (fn === listEvents) { count('listEvents'); const i = sc.issues.find(i => i.number === p.issue_number); if (i.eventsError) throw Object.assign(new Error('boom'), { status: 500 }); return i.events || []; }
    throw new Error('unexpected paginate');
  },
  rest: {
    repos: {
      get: async () => ({ data: { default_branch: 'main' } }),
      getBranch: async () => ({ data: { commit: { sha: sc.sha || 'a'.repeat(40) } } }),
      compareCommitsWithBasehead: async () => ({ data: { status: 'ahead', commits: sc.commits || [] } }),
    },
    actions: {
      listWorkflowRuns: async p => p.workflow_id === 'protected-paths-guard.yml'
        ? { data: { workflow_runs: [] } }
        : { data: { workflow_runs: [{ head_sha: sc.anchor || sc.sha || 'a'.repeat(40) }] } },
    },
    issues: {
      listForRepo, listEvents,
      get: async p => { count('getIssue'); return { data: sc.issues.find(i => i.number === p.issue_number) }; },
    },
  },
};
const context = { repo: { owner: 'o', repo: 'r' }, payload: { repository: { default_branch: 'main' } } };
process.env.MONITOR_ACTORS = sc.actors || '';
process.env.REVIEWED = 'false';
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction('github', 'context', 'core', src)(github, context, core).then(() => console.log(JSON.stringify(out)));
