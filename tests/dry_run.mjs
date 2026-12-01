// Dry run of inferpilot.js on InferPilot's own workflow runner (runtime/engine.mjs) with a scripted
// fake backend: no GPU, no network, no model. Each scenario scripts what the roles answer and
// asserts the phases InferPilot walks through, the roles it calls and the final status.
//
//   node tests/dry_run.mjs
//   node tests/dry_run.mjs --only feature,roles   # the scenarios whose names begin feature: or roles:
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { createRuntime, scriptBody } from '../runtime/engine.mjs';
import { BASELINE, CMD, DEFAULTS, MODE_DEFAULTS, ROLE_RE, RUN, WP, headAfter, parseInputs, soundG2, withKernelHandoff } from './fixtures/answers.mjs';

const INFERPILOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SCRIPT = path.join(INFERPILOT, 'inferpilot.js');
const onlyAt = process.argv.indexOf('--only');
const ONLY = onlyAt > 0 ? new Set(String(process.argv[onlyAt + 1] || '').split(',').filter(Boolean)) : null;
// role:PHASE -> the fields its answer must have, from the output contract of every prompt any scenario sent.
const CONTRACTS = new Map();
// Every phase a run entered, and the modes each scenario prefix's runs ran, as they happened.
const ENTERED = new Set();
const MODES_RUN = new Map();
const RESULTS = []; // every run's result, with the scenario it ran in
let SCENARIO = '';
const CALL_SITE = /call\(['"]([a-z_]+)['"], ['"]([a-z_]+)['"]/g;
// A role doc's section for one PHASE (## PHASE=bisect, not ## PHASE=bisect_fix), '' when it has none.
function phaseSection(doc, ph) {
  const m = new RegExp(`^## PHASE=${ph}(?![\\w])`, 'm').exec(doc);
  if (!m) return '';
  const end = doc.indexOf('\n## ', m.index + 1);
  return doc.slice(m.index, end < 0 ? undefined : end);
}

// What a round reports of a G3 that ran and passed (verify_engineer.md).
const G3_PASS = 'pass on c0ffee1: 49.3 h of 100k in / 1k out at c64, nothing drifts';

function makeBackend(overrides) {
  const calls = [];
  const counts = {};
  let head = ''; // the commit the task branch is at, as the implementer's answers leave it
  const b = { name: 'fake' };
  b.runAgent = async ({ prompt, model }) => {
    const m = ROLE_RE.exec(prompt);
    if (!m) throw new Error('prompt without role header');
    const key = `${m[1]}:${m[2]}`;
    const n = (counts[key] = (counts[key] || 0) + 1);
    const ins = parseInputs(prompt);
    calls.push({ key, n, ins, model, prompt, at: Date.now() });
    const contract = /## Output contract[\s\S]*?```json\n([\s\S]*?)\n```/.exec(prompt);
    if (contract) CONTRACTS.set(key, JSON.parse(contract[1]).required || []);
    const f = (overrides && overrides[key]) || DEFAULTS[key];
    if (!f) throw new Error(`no scripted answer for ${key}`);
    const ans = await f(ins, n, head);
    head = headAfter(key, ans, head);
    // A Verify answer that says nothing of G2's numbers measured it soundly, on the commit the branch is at:
    // a scenario about anything else need not spell them out. One about them gives its own g2, or g2: null for none.
    const sound = key === 'verify_engineer:verify' && ans && typeof ans === 'object' && !('g2' in ans) ? { ...ans, g2: soundG2(ins, head) } : ans;
    // So with G3 in a run with stress on, where an accepted round is held to its result: an answer that says
    // nothing of the gate ran it and passed. A scenario about it gives its own gates.G3, or gates: null for none.
    const full = key === 'verify_engineer:verify' && sound && typeof sound === 'object' && ins.stress === true && sound.gates !== null
      && !('G3' in (sound.gates || {})) ? { ...sound, gates: { ...(sound.gates || {}), G3: G3_PASS } } : sound;
    return { text: JSON.stringify(full) };
  };
  return { backend: b, calls };
}

// The script as Claude Code's Workflow tool runs it: the Workflow tool's eight globals, which have no control.
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const asWorkflowTool = (rt, args) => new AsyncFunction('agent', 'parallel', 'pipeline', 'phase', 'log', 'workflow', 'args', 'budget',
  scriptBody(readFileSync(SCRIPT, 'utf8')))(rt.agent, rt.parallel, rt.pipeline, rt.phase, rt.log,
  async () => { throw new Error('workflow(): not used'); }, args, { total: null, spent: () => 0, remaining: () => Infinity });

async function run(args, overrides, { control, workflowTool, schemaRetries = 0 } = {}) {
  const phases = [];
  const heads = [];
  const lines = [];
  let route = [];
  const { backend, calls } = makeBackend(overrides);
  const rt = createRuntime({
    backend,
    concurrency: 2,
    schemaRetries,
    ...(control ? { control } : {}),
    log: (msg) => {
      lines.push(msg);
      // "=== PHASE: X ===", "=== PHASE 3/10 [###-------]: X ===" or "=== PHASE (off the route): X ==="
      const m = /^=== PHASE(?: \d+\/\d+ \[[#-]+\]| \(off the route\))?: (.*?) ===/.exec(msg);
      if (m) {
        phases.push(m[1]);
        heads.push(msg);
        ENTERED.add(m[1]);
      }
      const r = /^\[inferpilot\] Route: (.+)$/.exec(msg);
      if (r) route = r[1].split('→').map((t) => t.trim());
    },
  });
  const modeDefaults = MODE_DEFAULTS[args.mode] || {};
  const runArgs = { inferpilot_dir: INFERPILOT, framework_dir: '/tmp/sglang', agent_retries: 1, ...modeDefaults, ...args };
  const result = workflowTool ? await asWorkflowTool(rt, runArgs) : await rt.runScript(SCRIPT, runArgs, 0);
  const prefix = SCENARIO.split(':')[0];
  if (result && result.mode) MODES_RUN.set(prefix, (MODES_RUN.get(prefix) || new Set()).add(result.mode));
  RESULTS.push({ scenario: SCENARIO, result });
  return { result, phases, heads, route, calls, lines, keys: calls.map((c) => c.key), summary: rt.summary() };
}

let failed = 0;
let passed = 0;
function check(cond, msg) {
  if (cond) passed++;
  else { failed++; console.error(`  FAIL: ${msg}`); }
}
const eqList = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// The run stopped at Intake with a question about `field`, before anything was set up.
const asks = (r, field) => r.result.status === 'needs_input' && r.result.stopped_at === 'Intake'
  && (r.result.questions || []).some((q) => q.field === field) && !r.keys.includes('director:setup');

const scenarios = [
  ['feature: straight path to a reviewable PR', async () => {
    const r = await run({ mode: 'feature', task: 'port HiSparse V2 to DeepSeek-V4.1' });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Spec', 'Recon', 'Design', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    check(r.heads[0] === '=== PHASE 1/10 [#---------]: Setup ===' && r.heads[9].startsWith('=== PHASE 10/10 [##########]: Report ===  so far: '),
      `phases numbered along the feature route: ${r.heads[0]} … ${r.heads[9]}`);
    check(r.summary.startsWith('10/10 phases of the route, '), `summary ${r.summary}`);
    check(r.result.done.map((d) => d.wp).join() === 'WP1,WP2', `done ${JSON.stringify(r.result.done)}`);
    check(r.result.pr && r.result.pr.push_command === 'git push origin inferpilot/task', 'push command surfaced, not executed');
    check(r.keys.filter((k) => k === 'curator:learn').length === 1, 'curator runs once');
  }],
  ['feature: unit gate fails once, feedback reaches the second round', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'test_engineer:unit': (ins, n) => (n === 1
        ? { wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', failure_summary: 'case 7 mismatches the reference' }
        : { wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const second = r.calls.filter((c) => c.key === 'implementer:implement')[1];
    check(second && second.ins.feedback === 'case 7 mismatches the reference', 'feedback passed to round 1');
  }],
  ['implement: a unit test that passes without the change is a failed round', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'test_engineer:unit': (ins, n) => ({ wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true,
        fails_without_change: n === 1 ? 'no' : 'mutant', left_running: '', incomplete: '', failure_summary: n === 1 ? 'passes on the parent: it never calls the new path' : '' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const rounds = r.calls.filter((c) => c.key === 'implementer:implement');
    check(rounds.length === 3 && rounds[1].ins.feedback.includes('cannot fail')
      && rounds[1].ins.feedback.includes('never calls the new path'), `feedback: ${rounds[1] && rounds[1].ins.feedback}`);
  }],
  ['implement: only a docs package may have nothing to fail', async () => {
    const asNa = (ins) => ({ wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true, fails_without_change: 'n/a', left_running: '', incomplete: '' });
    const docs = await run({ mode: 'feature', task: 't' }, {
      'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('D1', { kind: 'docs' })], gate_ok: true, perf_claim: '' }),
      'test_engineer:unit': asNa,
    });
    check(docs.result.status === 'ready_for_review', `docs: ${docs.result.status}`);
    const code = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, { 'test_engineer:unit': asNa });
    check(code.result.status === 'blocked' && code.result.stopped_at === 'Implement', `framework with n/a: ${code.result.status}`);
    check(code.keys.includes('implementer:rollback'), 'rolled back');
  }],
  ['feature: verify fails, investigation finds a fix, re-verify passes', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { all_pass: false, failures: [{ gate: 'G3', failure_class: 'catastrophic collapse', counts: '3/4 runs' }] }
        : { all_pass: true, failures: [] }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases.slice(4, 9), ['Implement', 'Verify', 'Investigate', 'Implement', 'Verify']), `phases ${r.phases}`);
    check(r.heads[6].startsWith('=== PHASE (off the route): Investigate ===') && r.heads[7].startsWith('=== PHASE 5/10 [#####-----]: Implement'),
      `Investigate is off the route; Implement keeps its place: ${r.heads[6]} | ${r.heads[7]}`);
    check(r.result.done.map((d) => d.wp).join() === 'WP1,WP2,FIX1', `done ${JSON.stringify(r.result.done)}`);
  }],
  ['feature: baseline bug is recorded and the gate is re-judged', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { all_pass: false, failures: [{ gate: 'G3', failure_class: 'catastrophic collapse' }] }
        : { all_pass: (ins.known_issues || []).length === 1, failures: [] }),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-002', title: 'whole-batch collapse' }, summary: 'same-pattern baseline fails the same way' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(r.result.known_issues.length === 1 && r.result.known_issues[0].id === 'KI-002', 'known issue recorded and passed to verify');
  }],
  ['spinoff: a failure the baseline shares gets the upstream issue that tracks it, or an issue draft', async () => {
    const bug = {
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { all_pass: false, failures: [{ gate: 'G3', failure_class: 'catastrophic collapse' }] }
        : { all_pass: true, failures: [] }),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-007', title: 'EP>1 garbles every request' } }),
    };
    const r = await run({ mode: 'feature', task: 't' }, bug);
    const sp = r.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(sp && sp.ins.known_issues.length === 1 && sp.ins.known_issues[0].id === 'KI-007', 'the spinoff sees the known issue');
    const at = r.keys.indexOf('issue_triager:spinoff');
    check(at >= 0 && at < r.keys.indexOf('director:report'), 'before the report');
    const rep = r.calls.find((c) => c.key === 'director:report');
    check(rep && rep.ins.spinoffs.length === 1 && rep.ins.spinoffs[0].draft_path === `${RUN}/spinoff/KI-007.md`
      && r.result.spinoffs.length === 1 && r.result.spinoffs[0].id === 'KI-007', 'the report and the result list the draft');
    check((r.result.next.user || []).some((u) => u.includes(`${RUN}/spinoff/KI-007.md`)), 'next.user asks the human to file the draft');
    const tracked = await run({ mode: 'feature', task: 't' }, { ...bug,
      'issue_triager:spinoff': () => ({ spinoffs: [{ id: 'KI-007', source: 'known_issue', status: 'tracked',
        upstream: 'sgl-project/sglang#51020 (open)' }] }) });
    check(tracked.result.spinoffs.length === 1 && tracked.result.spinoffs[0].upstream.includes('51020')
      && !tracked.result.spinoffs[0].draft_path, 'one already tracked upstream is linked, not drafted');
    const failed = await run({ mode: 'feature', task: 't' }, { ...bug, 'issue_triager:spinoff': () => null });
    check(failed.result.status === 'ready_for_review' && failed.keys.includes('director:report') && failed.result.spinoffs.length === 0,
      'a failed spinoff does not block the report');
    const diagnosed = await run({ mode: 'issue', task: 'i' }, {
      'investigator:diagnose': () => ({ verdict: 'baseline_bug', root_cause: 'pre-existing on main', known_issue: { id: 'KI-008' } }) });
    const dsp = diagnosed.keys.indexOf('issue_triager:spinoff');
    const reply = diagnosed.calls.find((c) => c.key === 'issue_triager:reply');
    check(diagnosed.result.status === 'diagnosed' && dsp >= 0 && dsp < diagnosed.keys.indexOf('issue_triager:reply')
      && reply.ins.spinoffs.length === 1, 'a diagnosed baseline bug: the spinoff runs before the reply, which sees it');
    const none = await run({ mode: 'issue', task: 'i' });
    check(!none.keys.includes('issue_triager:spinoff') && none.result.spinoffs.length === 0, 'no known issue, no spinoff');
  }],
  ['spinoff: a lead a role met on the way is listed, and checked on the base commit only with confirm_leads', async () => {
    const lead = { title: 'tokenizer test fails on main', observed: '3/3 KeyError', where: 'test_tokenizer.py', reproduce: 'pytest test_tokenizer.py' };
    const r = await run({ mode: 'feature', task: 't' }, { 'reviewer:review': () => ({ verdict: 'approve', findings: [], review_path: `${RUN}/review.md`, leads: [lead] }) });
    const sp = r.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(sp && sp.ins.leads.length === 1 && sp.ins.leads[0].title === lead.title && String(sp.ins.leads[0].from).startsWith('reviewer'),
      'a lead alone starts the spinoff, which sees it and where it came from');
    check(r.result.spinoffs.length === 1 && r.result.spinoffs[0].status === 'unconfirmed' && r.result.known_issues.length === 0,
      'an unconfirmed lead is listed, not made a known issue');
    const asked = await run({ mode: 'feature', task: 't', confirm_leads: 'true' },
      { 'reviewer:review': () => ({ verdict: 'approve', findings: [], review_path: `${RUN}/review.md`, leads: [lead] }) });
    const asp = asked.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(sp.ins.confirm_leads === false && asp && asp.ins.confirm_leads === true,
      'leads are checked on the base commit only when the task asks for it (confirm_leads)');
    const timedOut = await run({ mode: 'feature', task: 't', confirm_leads: true, agent_timeout_ms: 100 }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
        unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
      'verify_engineer:verify': async () => {
        await new Promise((resolve) => setTimeout(resolve, 400));
        return { all_pass: true, failures: [] };
      },
    });
    const tsp = timedOut.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(timedOut.result.status === 'blocked' && tsp && tsp.ins.confirm_leads === false
      && (tsp.ins.attention || []).some((a) => String(a.call).startsWith('verify_engineer'))
      && (tsp.ins.confirm_skipped || []).some((x) => x.startsWith('verify_engineer') && x.includes('timed out')),
      'after a timeout the spinoff confirms nothing, since the timed-out agent may still hold the GPUs, and is told why');
    const notAsked = await run({ mode: 'feature', task: 't', agent_timeout_ms: 100 }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
        unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
      'verify_engineer:verify': async () => {
        await new Promise((resolve) => setTimeout(resolve, 400));
        return { all_pass: true, failures: [] };
      },
    });
    const nsp = notAsked.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(nsp && nsp.ins.confirm_leads === false && (nsp.ins.confirm_skipped || []).length === 0,
      'confirm_skipped stays empty when the task never asked for confirmation');
    const atSetup = await run({ mode: 'feature', task: 't', confirm_leads: true, stop_after: 'Setup' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'pass', baseline: 'ok', branch: 'inferpilot/task',
        worktree: `${RUN}/wt`, gpu_ids: '0,1', ...BASELINE, leads: [lead] }),
    });
    const ssp = atSetup.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(ssp && ssp.ins.confirm_leads === false && (ssp.ins.confirm_skipped || []).some((x) => x.includes('Setup')),
      'a run that stopped at Setup confirms nothing on the base commit');
    const badBase = await run({ mode: 'feature', task: 't', confirm_leads: true }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'fail', baseline: 'sgl_kernel import error',
        branch: 'inferpilot/task', worktree: `${RUN}/wt`, gpu_ids: '0,1', leads: [lead] }),
    });
    const bsp = badBase.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(badBase.result.status === 'blocked' && badBase.result.stopped_at === 'Setup' && bsp && bsp.ins.confirm_leads === false
      && (bsp.ins.confirm_skipped || []).some((x) => x.includes('Setup')),
      'a run blocked at Setup by a failing baseline confirms nothing: every base run there would fail');
    check(!(r.result.next.user || []).some((u) => u.includes('issue draft')), 'an unconfirmed lead asks the human for nothing');
    const confirmed = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': () => ({ verdict: 'approve', findings: [], review_path: `${RUN}/review.md`, leads: [lead] }),
      'issue_triager:spinoff': () => ({ spinoffs: [{ id: 'KI-009', source: 'lead', status: 'drafted', draft_path: `${RUN}/spinoff/KI-009.md`,
        known_issue: { id: 'KI-009', title: lead.title }, base_import: `${RUN}/spinoff/base/python/sglang/__init__.py` }] }),
    });
    const learn = confirmed.calls.find((c) => c.key === 'curator:learn');
    check(confirmed.result.known_issues.some((k) => k.id === 'KI-009') && learn && learn.ins.known_issues.some((k) => k.id === 'KI-009'),
      'a lead the base commit confirms becomes a known issue the curator records');
    const wrongTree = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': () => ({ verdict: 'approve', findings: [], review_path: `${RUN}/review.md`, leads: [lead] }),
      'issue_triager:spinoff': () => ({ spinoffs: [{ id: 'KI-009', source: 'lead', status: 'drafted', draft_path: `${RUN}/spinoff/KI-009.md`,
        known_issue: { id: 'KI-009', title: lead.title }, base_import: `${RUN}/wt/python/sglang/__init__.py` }] }),
    });
    const w = wrongTree.result.spinoffs[0] || {};
    check(!wrongTree.result.known_issues.some((k) => k.id === 'KI-009') && w.status === 'unconfirmed' && !w.draft_path
      && String(w.note).includes(`${RUN}/wt/python`) && !(wrongTree.result.next.user || []).some((u) => u.includes('issue draft')),
      'a confirmation whose base run imported the task tree is not counted: unconfirmed, no draft to file');
    const wrep = wrongTree.calls.find((c) => c.key === 'director:report');
    check(w.withdrawn_draft === `${RUN}/spinoff/KI-009.md` && wrep && wrep.ins.spinoffs.some((x) => x.withdrawn_draft === w.withdrawn_draft),
      'the draft written for it is handed to the report as withdrawn');
    const dotdot = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': () => ({ verdict: 'approve', findings: [], review_path: `${RUN}/review.md`, leads: [lead] }),
      'issue_triager:spinoff': () => ({ spinoffs: [{ id: 'KI-009', source: 'lead', status: 'drafted', draft_path: `${RUN}/spinoff/KI-009.md`,
        known_issue: { id: 'KI-009', title: lead.title }, base_import: `${RUN}/base/../wt/python/sglang/__init__.py` }] }),
    });
    check(!dotdot.result.known_issues.some((k) => k.id === 'KI-009') && (dotdot.result.spinoffs[0] || {}).status === 'unconfirmed',
      'a base_import that leaves the base worktree through .. is not counted');
    const work = r.calls.find((c) => c.key === 'verify_engineer:verify');
    const report = r.calls.find((c) => c.key === 'director:report');
    check(work.prompt.includes('do not chase it') && !report.prompt.includes('do not chase it') && !sp.prompt.includes('do not chase it'),
      'working roles are told to hand leads on; the report and the spinoff are not');
    const issue = await run({ mode: 'issue', task: 'i' },
      { 'reviewer:review': () => ({ verdict: 'approve', findings: [], review_path: `${RUN}/review.md`, leads: [lead] }) });
    const reply = issue.calls.find((c) => c.key === 'issue_triager:reply');
    check(issue.keys.includes('issue_triager:spinoff') && reply && !reply.prompt.includes('do not chase it'),
      'the reply runs after the spinoff and takes no leads: nothing would hand them on');
    const scan = await run({ mode: 'scan' }, { 'scout:collect': () => ({ lock: 'acquired', run_dir: RUN, candidates_path: `${RUN}/c.json`,
      counts: {}, leads: [lead] }) });
    check(!scan.keys.includes('issue_triager:spinoff'), 'a scan takes no leads');
  }],
  ['next: knowledge changes the curator could not propose reach the user with the saved patch and why', async () => {
    const updates = [{ file: 'knowledge/known_issues.md', change: 'KI-007 added' }];
    const held = await run({ mode: 'feature', task: 't' }, { 'curator:learn': () => ({ updates, pr_url: '',
      patch_path: `${RUN}/knowledge.patch`, notes: 'GITHUB_TOKEN is not set' }) });
    const say = (held.result.next.user || []).find((u) => u.includes('knowledge.patch'));
    check(say && say.includes('GITHUB_TOKEN is not set')
      && say.endsWith(`:\n    python3 scripts/propose_knowledge.py --run-dir ${RUN} --body ${RUN}/knowledge_pr.md --patch ${RUN}/knowledge.patch`),
      `the saved patch is the user's to propose, with why the run did not, by a command on a line of its own that nothing follows: ${say}`);
    check(held.result.knowledge_notes === 'GITHUB_TOKEN is not set' && held.result.knowledge_patch === `${RUN}/knowledge.patch`,
      'the curator\'s notes and its patch are in the result');
    const opened = await run({ mode: 'feature', task: 't' }, { 'curator:learn': () => ({ updates,
      pr_url: 'https://github.com/o/inferpilot/pull/7', patch_path: `${RUN}/knowledge.patch`, notes: '' }) });
    check(opened.result.next.user.some((u) => u.endsWith('pull/7')) && !opened.result.next.user.some((u) => u.includes('--patch'))
      && opened.result.knowledge_patch === '', 'a pull request that is open needs no patch proposed');
    check(say.includes(`Unless exp_root is on a host mount, ${RUN} goes with the task's container: copy it out first, under the same name,`
      + ' which the branch takes, and give the command\'s three paths as they are in the copy'),
      `the user is told the run directory may not outlive the container, and what the command needs of a copy: ${say}`);
    const odd = await run({ mode: 'feature', task: 't' }, { 'curator:learn': () => ({ updates, pr_url: '',
      patch_path: `${RUN}/my runs/it's; echo x.patch`, notes: 'GITHUB_TOKEN is not set' }) });
    const quoted = (odd.result.next.user || []).find((u) => u.includes('--patch')) || '';
    check(quoted.endsWith(`--run-dir ${RUN} --body ${RUN}/knowledge_pr.md --patch '${RUN}/my runs/it'\\''s; echo x.patch'`),
      `a path with a space or a quote is one word of the command the user pastes, and the command's last: ${quoted}`);
    const refused = await run({ mode: 'feature', task: 't' }, { 'curator:learn': () => ({ updates, pr_url: '', patch_path: '',
      notes: 'exit 3: knowledge/known_issues.md line 12 names a local path' }) });
    const left = (refused.result.next.user || []).find((u) => u.includes('no patch of them was saved')) || '';
    check(left.includes('exit 3: knowledge/known_issues.md line 12 names a local path') && left.includes(`${INFERPILOT}/knowledge`)
      && left.includes('goes with the task\'s container') && !refused.result.next.user.some((u) => u.includes('--patch')),
      `changes neither proposed nor saved reach the user with the curator's reason and where they are: ${left}`);
    const none = await run({ mode: 'feature', task: 't' }, { 'curator:learn': () => ({ updates: [], pr_url: '', patch_path: '', notes: '' }) });
    check(!(none.result.next.user || []).some((u) => u.includes('knowledge')), 'a curator that changed nothing leaves the user nothing to propose');
    // No answer is not "changed nothing": the curator may have edited knowledge/ and saved a patch before it.
    const where = [`${INFERPILOT}/knowledge`, `${RUN}/knowledge.patch`, `${RUN}/knowledge_pr.md`,
      'the checkout and the run directory go with the task\'s container: copy what is there out'];
    const silent = await run({ mode: 'feature', task: 't' }, { 'curator:learn': () => null });
    const unknown = (silent.result.next.user || []).filter((u) => u.includes('knowledge'));
    check(unknown.length === 1 && unknown[0].startsWith('the curator returned no answer, so what it changed under knowledge/ is not known: look at')
      && where.every((w) => unknown[0].includes(w)) && !unknown[0].includes('stop it')
      && silent.result.knowledge_notes === 'the curator returned no answer',
      `a curator without an answer leaves the user what to look at and keep: ${unknown}`);
    const late = await run({ mode: 'feature', task: 't', agent_timeout_ms: 100 }, { 'curator:learn': async () => {
      await new Promise((r) => setTimeout(r, 400));
      return { updates, pr_url: '', patch_path: `${RUN}/knowledge.patch`, notes: '' };
    } });
    const running = (late.result.next.user || []).filter((u) => u.includes('knowledge'));
    check(running.length === 1 && running[0].startsWith('the curator timed out, so what it changed under knowledge/ is not known: it may still be'
      + ' editing or proposing, so stop it first. Then look at') && where.every((w) => running[0].includes(w))
      && late.result.knowledge_notes === 'the curator timed out' && !late.result.knowledge_patch,
      `a curator that timed out is stopped first, and its answer, which came late, is not used: ${running}`);
    const doc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'curator.md'), 'utf8'), 'learn').replace(/\s+/g, ' ');
    check(doc.includes('return it as `patch_path`') && doc.includes('only where `RUN_DIR` does, with `exp_root` on a host mount'),
      'the curator returns the patch, which outlives the container only on a host mount');
    check(doc.includes('When neither exists') && doc.includes('`notes` says what it refused') && doc.includes('`--dry-run` writes none')
      && doc.includes('`knowledge.patch.earlier`'), 'the curator says why nothing was saved, and what a refusal does to an earlier patch');
    check(doc.includes('So does a file of the run named after it (`spinoff/KI-007.md`), in the change and in the description')
      && doc.includes('The same when it can make no patch of the change and says why (exit 1): a file that is not UTF-8 text, a binary'
        + ' file, a symbolic link'), 'the curator knows which names keep their number, and that a change no patch is made of is refused');
  }],
  ['feature: investigation budget is bounded', async () => {
    const r = await run({ mode: 'feature', task: 't', max_investigate_rounds: 2 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G3' }] }),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-x' } }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Verify', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(r.keys.filter((k) => k === 'verify_engineer:verify').length === 3, 'verify runs max_investigate_rounds + 1 times');
  }],
  ['feature: a report-only item that misses is reported, never investigated', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'ACC-3 simple_qa', blocking: false }] }),
    });
    check(!r.keys.includes('investigator:investigate'), 'no investigation for a report-only miss');
    check(r.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'pass' && /missed without blocking: ACC-3 simple_qa/.test(p.summary)),
      'the miss is in the Verify note');
    const mixed = await run({ mode: 'feature', task: 't', max_investigate_rounds: 1 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2' }, { gate: 'ACC-3', blocking: false }] }),
      'investigator:investigate': () => ({ verdict: 'inconclusive' }),
    });
    check(mixed.result.status === 'blocked' && mixed.result.stopped_at === 'Verify', `a blocking miss still fails: ${mixed.result.status}`);
    const inv = mixed.calls.find((c) => c.key === 'investigator:investigate');
    check(inv && eqList(inv.ins.failures.map((f) => f.gate), ['G2']), 'the investigator gets the blocking failures only');
  }],
  ['feature: a G3 failure the baseline shares is recorded once, then reported as failed without blocking', async () => {
    const r = await run({ mode: 'feature', task: 't', stress: true, client_script: '/s/client.sh' }, {
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { all_pass: false, gates: { G3: 'fail' },
          failures: [{ gate: 'G3', failure_class: 'crash', counts: 'feature: hour 31; baseline control: hour 27' }] }
        // not blocking only once the known issue has reached the verify engineer: without it, a second investigation
        : { all_pass: false, gates: { G3: 'fail on 1a2b3c4: the baseline too (KI-009)' },
          failures: [{ gate: 'G3', failure_class: 'crash', blocking: !(ins.known_issues || []).some((k) => k.id === 'KI-009') }] }),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-009', title: 'the server does not hold the load' },
        summary: 'the control in the ledger failed the same way' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(r.keys.filter((k) => k === 'verify_engineer:verify').length === 2
      && r.keys.filter((k) => k === 'investigator:investigate').length === 1, 'one investigation, then one round that does not block');
    const inv = r.calls.find((c) => c.key === 'investigator:investigate');
    check(inv && inv.ins.failures.length === 1 && inv.ins.failures[0].gate === 'G3' && inv.ins.failures[0].counts.includes('baseline control'),
      'the investigator gets the failure with what its control showed');
    const second = r.calls.filter((c) => c.key === 'verify_engineer:verify')[1];
    check(second && (second.ins.known_issues || []).some((k) => k.id === 'KI-009'), 'the next round is given the known issue');
    check(r.result.known_issues.length === 1 && r.result.known_issues[0].id === 'KI-009' && r.keys.includes('issue_triager:spinoff'),
      'the known issue is recorded, and someone hears of it');
    check(r.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'pass' && /missed without blocking: G3/.test(p.summary)),
      'the Verify note says G3 failed');
  }],
  ['verify: a round is accepted on G2\'s numbers, which the run checks, and not on the words they are reported in', async () => {
    // gates.G2 is a sentence: "pass 0.893 vs 0.895 (1319 q)" can stand over a set that was cut short, over another
    // commit's scores, or over a percentage. The answer carries the numbers apart (g2), and a round the run would
    // accept is held to them wherever gsm8k is put to the change.
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const gsm8k = (over) => ({ set: 'gsm8k', fix: 0.893, base: 0.895, questions: 1319, answered: 1319, base_answered: 1319, ...over });
    const numbers = (over, sets) => ({ commit: 'c_WP2', base_commit: 'base0f1e2d3c', sets: sets || [gsm8k()], ...over });
    const round = (g2, more) => ({ 'verify_engineer:verify': () => ({ all_pass: true, gates: { G0: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q)' },
      failures: [], ...more, g2 }) });
    const feature = { mode: 'feature', task: 't' };
    const refusedFor = (r, why) => r.result.status === 'blocked' && r.result.stopped_at === 'Verify' && !r.keys.includes('investigator:investigate')
      && r.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'fail'
        && p.summary.startsWith("the round was accepted, and G2's numbers do not bear it out: ") && p.summary.includes(why));
    const why = (r) => (r.result.phases.filter((p) => p.phase === 'Verify').pop() || {}).summary;
    const noBase = { base: undefined, base_answered: undefined };
    const unserved = 'the base does not start on this configuration';

    const fine = await run(feature, round(numbers()));
    check(fine.result.status === 'ready_for_review', `sound numbers of the commit under verification: ${ended(fine)}`);
    for (const [what, g2, reason] of [
      ['no numbers', undefined, 'it gives no scores (g2)'],
      ['no set', numbers({}, []), 'it gives no scores (g2)'],
      ['a percentage in place of a fraction', numbers({}, [gsm8k({ fix: 89.3 })]), "gsm8k: the change's score is no fraction between 0 and 1 (89.3)"],
      ['no score of the change', numbers({}, [gsm8k({ fix: undefined })]), "gsm8k: the change's score is no fraction between 0 and 1 (undefined)"],
      ['a baseline score that is no fraction', numbers({}, [gsm8k({ base: 89.5 })]), "gsm8k: the baseline's score is no fraction between 0 and 1 (89.5)"],
      ['no number of questions', numbers({}, [gsm8k({ questions: 0, answered: 0 })]), 'gsm8k: it does not say how many questions the set has'],
      ['a question the change did not answer', numbers({}, [gsm8k({ answered: 1300 })]), 'gsm8k: the change answered 1300 of 1319 questions'],
      ['a question the baseline did not answer', numbers({}, [gsm8k({ base_answered: 1000 })]), 'gsm8k: the baseline answered 1000 of 1319 questions'],
      ["another commit's scores", numbers({ commit: 'c_WP1' }), 'its scores are of c_WP1, and the commit under verification is c_WP2'],
      ['no commit', numbers({ commit: '' }), 'its scores name no commit of the change (g2.commit)'],
      ['a baseline measured on the change itself', numbers({ base_commit: 'c_WP2' }), "the baseline it names is the change's own commit (c_WP2)"],
      ['a baseline score of no commit', numbers({ base_commit: '' }), "gsm8k: the baseline's score names no commit (g2.base_commit)"],
      // Setup measured a feature's baseline on the task's base: scores of any other commit are not that baseline.
      ['a baseline of another commit than the one Setup measured', numbers({ base_commit: 'aaa1111' }),
        "the baseline it names is aaa1111, and the one Setup measured is the task's base, base0f1e2d3c"],
      ['more than a point below the baseline', numbers({}, [gsm8k({ fix: 0.84 })]),
        "gsm8k: 0.84 is more than a point below the baseline's 0.895, and G2 is not among the round's failures that do not block"],
      // The baseline of a feature is Setup's measurement, set by set: the round copies it. A score of the baseline
      // that is not the one Setup recorded hides a loss as easily as it shows one; a set Setup measured is not left
      // out; and a baseline Setup did not measure is none.
      ["a baseline score that is not Setup's", numbers({}, [gsm8k({ fix: 0.84, base: 0.85 })]), "gsm8k: it gives the baseline's score as 0.85, and Setup measured 0.895"],
      ['a baseline of a set Setup did not measure', numbers({}, [gsm8k(), { set: 'gpqa_diamond', fix: 0.41, base: 0.42, questions: 198, answered: 198, base_answered: 198 }]),
        'gpqa_diamond: Setup measured no baseline of it, and the round gives one (0.42)'],
      // A set of G2's is reported under G2 or under an item of the acceptance matrix. Under another gate of the run,
      // that gate's failure, which says nothing of accuracy, would excuse the loss.
      ['a set reported under another gate of the run', numbers({}, [gsm8k({ fix: 0.84, gate: 'G3' })]),
        "gsm8k: it is reported under G3, which is no gate of accuracy: a set is G2's, or an accuracy item of the acceptance matrix's (ACC-<n>)"],
      ['a set reported under a stability item of the acceptance matrix', numbers({}, [gsm8k({ fix: 0.84, gate: 'STB-1' })]),
        'gsm8k: it is reported under STB-1, which is no gate of accuracy'],
      ['a set reported under a requirement of the acceptance matrix', numbers({}, [gsm8k({ gate: 'REQ-1' })]),
        'gsm8k: it is reported under REQ-1, which is no gate of accuracy'],
      // A feature always has the baseline Setup measured: only a fix can be without one.
      ['no baseline', numbers({ base_commit: '' }, [gsm8k(noBase)]), 'gsm8k: it gives no score of the baseline, which Setup measured'],
      ['no baseline, with a reason', numbers({ base_commit: '', no_baseline: unserved }, [gsm8k(noBase)]),
        `it says that there is no baseline (${unserved}), and Setup measured one: only a fix can be without`],
      ['a second set that was cut short', numbers({}, [gsm8k(), { set: 'gpqa_diamond', gate: 'ACC-2', fix: 0.41, base: 0.42, questions: 198, answered: 150,
        base_answered: 198 }]), 'gpqa_diamond: the change answered 150 of 198 questions'],
      // InferPilot's harness puts gsm8k to every change, all 1319 questions of it: another set in its place, or a
      // part of the set with every question of that part answered, is not G2.
      ['another set in place of gsm8k', numbers({}, [{ set: 'gpqa_diamond', fix: 0.41, base: 0.42, questions: 198, answered: 198, base_answered: 198 }]),
        "gsm8k is not among its sets (gpqa_diamond), and InferPilot's harness puts it to every change"],
      ['a part of gsm8k', numbers({}, [gsm8k({ questions: 100, answered: 100, base_answered: 100 })]),
        'gsm8k: 100 questions, and the set has 1319: a part of a set is a smoke test, not a result'],
      ['a part of a second set', numbers({}, [gsm8k(), { set: 'simple_qa', fix: 0.4, base: 0.4, questions: 500, answered: 500, base_answered: 500 }]),
        'simple_qa: 500 questions, and the set has 4326'],
      ['a budget that is no fraction', numbers({}, [gsm8k({ budget: 2 })]), 'gsm8k: its budget is no fraction between 0 and 1 (2)'],
      // One entry for a set: with two, the round could be held to the better one.
      ['a set given twice', numbers({}, [gsm8k(), gsm8k({ fix: 0.84 })]), 'gsm8k is among its sets twice'],
      // A set the harness does not know by a fixed size is held to no size of its own, whatever it is called.
      ['a set named like a built-in, cut short', numbers({}, [gsm8k(), { set: 'constructor', fix: 0.5, base: 0.5, questions: 10, answered: 9, base_answered: 10 }]),
        'constructor: the change answered 9 of 10 questions'],
    ]) {
      const r = await run(feature, round(g2));
      check(refusedFor(r, reason), `${what}: the round is not accepted on its words: ${ended(r)}, ${why(r)}`);
    }
    // The bound is a point: exactly a point below passes, as the doctrine has it.
    const atBound = await run(feature, round(numbers({}, [gsm8k({ fix: 0.885, base: 0.895 })])));
    check(atBound.result.status === 'ready_for_review', `a point below the baseline is within the bound: ${ended(atBound)}`);
    // Another budget is the user's to name. The round says which set the task gives one, the numbers are held to
    // it, and the run record says so: it is the round's word that the task names it.
    const twoPoints = (over) => numbers({}, [gsm8k({ fix: 0.876, base: 0.895, budget: 0.02, ...over })]);
    const within = await run(feature, round(twoPoints()));
    check(within.result.status === 'ready_for_review' && within.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'budget'
      && p.summary.startsWith('G2 judged gsm8k on a budget of 2 points, which the round says the task names')),
      `a set within the budget the task names for it is accepted, and the record says on which: ${ended(within)}`);
    check(!fine.result.phases.some((p) => p.verdict === 'budget'), 'a round judged on a point says nothing of budgets');
    const beyond = await run(feature, round(twoPoints({ fix: 0.87 })));
    const unnamed = await run(feature, round(twoPoints({ budget: undefined })));
    check(refusedFor(beyond, "gsm8k: 0.87 is more than 2 points below the baseline's 0.895")
      && refusedFor(unnamed, "gsm8k: 0.876 is more than a point below the baseline's 0.895"),
      `beyond its budget, or with none named, the set is not accepted: ${why(beyond)} / ${why(unnamed)}`);
    // A task's own accuracy script measures what it measures: its sets and their sizes are not the harness's, and
    // Setup's record of the baseline says which they are.
    const theirs = { ...feature, accuracy_script: '/s/accuracy.sh' };
    const measured = (sets) => ({ 'director:setup': () => ({ ...DEFAULTS['director:setup'](), baseline_accuracy: sets }) });
    const own = await run(theirs, { ...measured([{ set: 'inhouse_qa', score: 0.712, questions: 100 }]),
      ...round(numbers({}, [{ set: 'inhouse_qa', fix: 0.71, base: 0.712, questions: 100, answered: 100, base_answered: 100 }])) });
    const ownPart = await run(theirs, { ...measured([{ set: 'gsm8k', score: 0.895, questions: 200 }]),
      ...round(numbers({}, [gsm8k({ questions: 200, answered: 200, base_answered: 200 })])) });
    check(own.result.status === 'ready_for_review' && ownPart.result.status === 'ready_for_review',
      `with the task's own accuracy script the sets are its own: ${ended(own)}, ${ended(ownPart)}`);
    const otherSize = await run(theirs, { ...measured([{ set: 'inhouse_qa', score: 0.712, questions: 100 }]),
      ...round(numbers({}, [{ set: 'inhouse_qa', fix: 0.71, base: 0.712, questions: 80, answered: 80, base_answered: 80 }])) });
    check(refusedFor(otherSize, "inhouse_qa: 80 questions, and Setup's baseline has 100"),
      `and a set is as large as it was for the baseline: ${ended(otherSize)}, ${why(otherSize)}`);
    // A set that misses under a gate of its own, which the round lists among its failures as one that does not
    // block (a report-only item of the acceptance matrix): the round is accepted as it was. Not listed, it is not.
    const second = { set: 'simple_qa', gate: 'ACC-3', fix: 0.30, base: 0.36, questions: 4326, answered: 4326, base_answered: 4326 };
    const both3 = measured([...BASELINE.baseline_accuracy, { set: 'simple_qa', score: 0.36, questions: 4326 }]);
    const reportOnly = await run(feature, { ...both3, ...round(numbers({}, [gsm8k(), second]), { all_pass: false, failures: [{ gate: 'ACC-3', blocking: false }] }) });
    check(reportOnly.result.status === 'ready_for_review', `a miss the round lists as one that does not block is its own report: ${ended(reportOnly)}`);
    const unlisted = await run(feature, { ...both3, ...round(numbers({}, [gsm8k(), second])) });
    check(refusedFor(unlisted, "simple_qa: 0.3 is more than a point below the baseline's 0.36, and ACC-3 is not among the round's failures that do not block"),
      `the same miss, not listed, is not accepted: ${ended(unlisted)}, ${why(unlisted)}`);
    // A failure of another gate that does not block (a G3 the baseline shares) excuses no set, whatever the set says
    // its gate is: the loss is refused with the stability failure listed.
    for (const gate of ['G3', 'STB-1', 'CMP-2', 'ENG-1']) {
      const borrowed = await run(feature, round(numbers({}, [gsm8k({ fix: 0.84, gate })]), { all_pass: false, failures: [{ gate, blocking: false }] }));
      check(refusedFor(borrowed, `gsm8k: it is reported under ${gate}, which is no gate of accuracy`),
        `a failure of ${gate} that does not block excuses no loss of accuracy: ${ended(borrowed)}, ${why(borrowed)}`);
    }
    // A report-only item that the round lists as failed without blocking stops nothing, whatever became of its
    // run: questions left unanswered, or a harness that ended without its report. Its numbers are held to nothing.
    for (const [what, entry] of [['questions unanswered', { ...second, fix: undefined, answered: 4000 }], ['no report', { set: 'simple_qa', gate: 'ACC-3' }]]) {
      const partial = await run(feature, { ...both3, ...round(numbers({}, [gsm8k(), entry]), { all_pass: false, failures: [{ gate: 'ACC-3', blocking: false }] }) });
      const strict = await run(feature, { ...both3, ...round(numbers({}, [gsm8k(), entry])) });
      check(partial.result.status === 'ready_for_review' && strict.result.status === 'blocked' && strict.result.stopped_at === 'Verify',
        `a report-only item with ${what}, listed as one that does not block, stops nothing; not listed, it is not accepted: ${ended(partial)}, ${ended(strict)}`);
    }
    // gsm8k is no such item, under whatever gate the round reports it: every change answers for it whole.
    const mandatory = await run(feature, round(numbers({}, [gsm8k({ gate: 'ACC-1', answered: 1300 })]), { all_pass: false, failures: [{ gate: 'ACC-1', blocking: false }] }));
    check(refusedFor(mandatory, 'gsm8k: the change answered 1300 of 1319 questions'),
      `gsm8k cut short is not excused as a report-only item: ${ended(mandatory)}, ${why(mandatory)}`);
    // Nor is a set of G2's own, which a task's accuracy script can name as it likes: a G2 failure that does not
    // block (a known issue of the baseline) excuses a loss, not a set that was cut short.
    const ownShort = await run(theirs, { ...measured([{ set: 'inhouse_qa', score: 0.712, questions: 100 }]),
      ...round(numbers({}, [{ set: 'inhouse_qa', fix: 0.71, base: 0.712, questions: 100, answered: 90, base_answered: 100 }]),
        { all_pass: false, failures: [{ gate: 'G2', blocking: false }] }) });
    check(refusedFor(ownShort, 'inhouse_qa: the change answered 90 of 100 questions'),
      `a set of G2's own that was cut short is not excused by a G2 failure that does not block: ${ended(ownShort)}, ${why(ownShort)}`);
    // A report-only item is an addition to what a change answers for. A round whose every set is one it lists as
    // failed has put no number to the change: a task's own script names its sets as it likes, one of them counts.
    const onlyReports = await run(theirs, { ...measured([{ set: 'inhouse_qa', score: 0.712, questions: 100 }]),
      ...round(numbers({}, [{ set: 'inhouse_qa', gate: 'ACC-1' }]), { all_pass: false, failures: [{ gate: 'ACC-1', blocking: false }] }) });
    check(refusedFor(onlyReports, 'every set it gives is a report-only item that the round lists as failed'),
      `a round with nothing but report-only items that failed is not accepted: ${ended(onlyReports)}, ${why(onlyReports)}`);
    // The record names the budget of a set that was compared with its baseline, and of no other: not of a
    // report-only item that was held to nothing.
    const budgeted = (r) => r.result.phases.filter((p) => p.phase === 'Verify' && p.verdict === 'budget').map((p) => p.summary);
    const reported = await run(feature, { ...both3, ...round(numbers({}, [gsm8k(), { ...second, budget: 0.05 }]),
      { all_pass: false, failures: [{ gate: 'ACC-3', blocking: false }] }) });
    check(reported.result.status === 'ready_for_review' && !budgeted(reported).length,
      `a report-only item's budget is not recorded as one the set was judged on: ${JSON.stringify(budgeted(reported))}`);
    // The change is judged against the score Setup measured, not against the round's copy of it: a copy rounded
    // down within the tolerance does not move the bound.
    const exact = measured([{ set: 'gsm8k', score: 0.8954, questions: 1319 }]);
    const rounded = await run(feature, { ...exact, ...round(numbers({}, [gsm8k({ fix: 0.885, base: 0.895 })])) });
    const inside = await run(feature, { ...exact, ...round(numbers({}, [gsm8k({ fix: 0.8855, base: 0.895 })])) });
    check(refusedFor(rounded, "gsm8k: 0.885 is more than a point below the baseline's 0.8954") && inside.result.status === 'ready_for_review',
      `the bound is a point below the score Setup measured: ${why(rounded)} / ${ended(inside)}`);
    // Every set Setup measured the baseline on is in the round's numbers: one that is left out was not compared.
    const dropped = await run(feature, { ...both3, ...round(numbers()) });
    check(refusedFor(dropped, 'Setup measured the baseline on simple_qa as well, and the round gives no numbers of it'),
      `a set of the baseline that the round leaves out is not accepted: ${ended(dropped)}, ${why(dropped)}`);
    // A baseline that comes back from Setup without its commit or its accuracy leaves a round nothing to be held
    // to: the run stops at Setup, before the work.
    // Its record of the accuracy is taken whole, or not at all: one entry that is wrong would leave a set out of
    // what a round is held to, or a size unchecked. With InferPilot's harness the baseline is what a round has to
    // be: gsm8k among its sets, and every set whole.
    const record = (flaw) => `its accuracy, set by set (baseline_accuracy: ${flaw})`;
    const gpqa = { set: 'gpqa_diamond', score: 0.42, questions: 198 };
    for (const [what, lacking, said] of [['its commit', { base_commit: '' }, 'the commit it is on (base_commit)'],
      ['its accuracy', { baseline_accuracy: [] }, record('none returned')],
      ['a score that is a fraction', { baseline_accuracy: [{ set: 'gsm8k', score: 89.5, questions: 1319 }] },
        record('gsm8k: its score is no fraction between 0 and 1 (89.5)')],
      ['a sound second entry', { baseline_accuracy: [...BASELINE.baseline_accuracy, { ...gpqa, score: 42 }] },
        record('gpqa_diamond: its score is no fraction between 0 and 1 (42)')],
      ['the size of a set', { baseline_accuracy: [{ set: 'gsm8k', score: 0.895 }] }, record('gsm8k: it does not say how many questions the set has (undefined)')],
      ['the whole of gsm8k', { baseline_accuracy: [{ set: 'gsm8k', score: 0.895, questions: 200 }] }, record('gsm8k: 200 questions, and the set has 1319')],
      ['gsm8k', { baseline_accuracy: [gpqa] }, record('gsm8k is not among its sets')],
      ['one entry for a set', { baseline_accuracy: [...BASELINE.baseline_accuracy, ...BASELINE.baseline_accuracy] }, record('gsm8k is there twice')]]) {
      const bare = await run(feature, { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), ...lacking }) });
      check(bare.result.status === 'blocked' && bare.result.stopped_at === 'Setup' && !bare.keys.includes('implementer:implement')
        && bare.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.startsWith(`Setup measured a baseline and did not return ${said}`)),
        `a feature's Setup without ${what} of the baseline stops the run there: ${ended(bare)}, ${(bare.result.phases.find((p) => p.phase === 'Setup') || {}).summary}`);
    }
    // A task's own accuracy script has its own sets and sizes, and still says how large each is.
    const sizeless = await run(theirs, measured([{ set: 'inhouse_qa', score: 0.712 }]));
    check(sizeless.result.status === 'blocked' && sizeless.result.stopped_at === 'Setup'
      && sizeless.result.phases.some((p) => p.phase === 'Setup' && /inhouse_qa: it does not say how many questions the set has \(undefined\); a task's own accuracy script has to give each set's size and answers in its results \(templates\/task_definition\.md §1\.1\)/.test(p.summary)),
      `a set of the task's own without its size stops at Setup too, and the user is told what the script has to give: ${ended(sizeless)}`);
    // A round that fails is not held to its numbers: its failure is investigated, as before.
    const failing = await run(feature, { 'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, left_running: '', g2: undefined,
      failures: [{ gate: 'G2', blocking: true, evidence: 'gsm8k 0.84 against 0.89' }] } : DEFAULTS['verify_engineer:verify']()) });
    check(failing.result.status === 'ready_for_review' && failing.keys.includes('investigator:investigate'),
      `a failing round goes to the investigator whatever its numbers: ${ended(failing)}`);
    // A blocking failure is a failure whatever all_pass says: an answer that gives both, with a five-point loss, is
    // not accepted over the gate it reports as failed, nor stopped as a pass the numbers refuse. It is investigated.
    const lost = numbers({}, [gsm8k({ fix: 0.84 })]);
    const both = await run(feature, { 'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: true, left_running: '', g2: lost,
      gates: { G2: 'fail 0.84 vs 0.89 (1319 q)' }, failures: [{ gate: 'G2', blocking: true, evidence: 'gsm8k 0.84 against 0.89' }] }
      : DEFAULTS['verify_engineer:verify']()) });
    check(both.result.status === 'ready_for_review' && both.keys.includes('investigator:investigate')
      && both.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'warning'
        && p.summary === 'round 0 says that every gate passes (all_pass) and lists a blocking failure (G2): the failure stands'),
      `a blocking failure stands against all_pass, and is investigated: ${ended(both)}`);
    // A set where the change left questions unanswered has no score to give, and its round has a failure to report:
    // the answer is taken without the score, and the failure reaches the investigator.
    const unanswered = await run(feature, { 'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, left_running: '',
      g2: numbers({}, [gsm8k({ fix: undefined, answered: 1287 })]), gates: { G2: 'fail: 32 of 1319 questions got no answer' },
      failures: [{ gate: 'G2', blocking: true, evidence: '32 requests rejected' }] } : DEFAULTS['verify_engineer:verify']()) });
    check(unanswered.result.status === 'ready_for_review' && unanswered.keys.includes('investigator:investigate'),
      `a set without a score is reported, and its failure is investigated: ${ended(unanswered)}, ${why(unanswered)}`);
    // So it is where the harness ended without its report, and there is no count of answers to give either.
    const noReport = await run(feature, { 'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, left_running: '',
      g2: { commit: 'c_WP2', sets: [{ set: 'gsm8k' }] }, gates: { G2: 'fail: evalscope ended without a report' },
      failures: [{ gate: 'G2', blocking: true, evidence: 'no report under RESULT_ROOT' }] } : DEFAULTS['verify_engineer:verify']()) });
    check(noReport.result.status === 'ready_for_review' && noReport.keys.includes('investigator:investigate'),
      `a set without its counts is reported, and its failure is investigated: ${ended(noReport)}, ${why(noReport)}`);

    // A fix is held to them where gsm8k is put to it: when it changes code the server runs, on a model that answers
    // text questions. The commit is the fix's.
    const issue = { mode: 'issue', task: 'i' };
    const fixed = await run(issue, round(numbers({ commit: 'c_WP1' })));
    const stale = await run(issue, round(numbers({ commit: 'base0f1e2d3c', base_commit: 'aaa1111' })));
    check(fixed.result.status === 'ready_for_review' && refusedFor(stale, 'its scores are of base0f1e2d3c, and the commit under verification is c_WP1'),
      `a fix's scores are those of the fix's commit: ${ended(fixed)}, ${ended(stale)}`);
    const none = await run(issue, round(undefined));
    check(refusedFor(none, 'it gives no scores (g2)'), `a fix that changes code the server runs has numbers to show: ${ended(none)}`);
    // A fix's base can be the server that does not start. It is then compared with the last commit that served the
    // configuration, which is not the task's base, or has no baseline at all: the answer says why, and the score
    // is reported and not judged.
    // Its baseline is the round's own measurement: Setup measures none for a fix, and what a Setup returns of one is
    // not what the fix is held to.
    const served = await run(issue, round(numbers({ commit: 'c_WP1', base_commit: 'aaa1111' }, [gsm8k({ base: 0.9 })])));
    const alone = await run(issue, round(numbers({ commit: 'c_WP1', base_commit: '', no_baseline: unserved }, [gsm8k(noBase)])));
    check(served.result.status === 'ready_for_review' && alone.result.status === 'ready_for_review',
      `a fix compared with the last commit that served, or with no baseline and the reason: ${ended(served)}, ${ended(alone)}`);
    // A score without a baseline was compared with nothing: a budget given with it is not recorded as judged.
    const unjudged = await run(issue, round(numbers({ commit: 'c_WP1', base_commit: '', no_baseline: unserved }, [gsm8k({ ...noBase, budget: 0.02 })])));
    check(unjudged.result.status === 'ready_for_review' && !unjudged.result.phases.some((p) => p.verdict === 'budget'),
      `a fix's score without a baseline is judged on no budget: ${ended(unjudged)}`);
    for (const [what, g2, reason] of [
      ['no baseline and no reason', numbers({ commit: 'c_WP1', base_commit: '' }, [gsm8k(noBase)]),
        'gsm8k: it gives no score of the baseline, and no reason why there is none (g2.no_baseline)'],
      // A baseline that ran and left questions unanswered has no score either: that is not a fix without a baseline.
      ['a baseline cut short, given as none', numbers({ commit: 'c_WP1', no_baseline: unserved }, [gsm8k({ base: undefined, base_answered: 1000 })]),
        'gsm8k: the baseline answered 1000 of 1319 questions and has no score: it ran, so the fix is not one without a baseline'],
      ['a baseline score, and a reason why there is none', numbers({ commit: 'c_WP1', no_baseline: unserved }),
        `gsm8k: it gives a score of the baseline, and says that there is none (${unserved})`],
    ]) {
      const r = await run(issue, round(g2));
      check(refusedFor(r, reason), `a fix, ${what}: the round is not accepted on its words: ${ended(r)}, ${why(r)}`);
    }
    // A fix to tests, documentation or CI files alone has no G2, and no numbers to show.
    const testsOnly = await run(issue, round(undefined, { gates: { G2: 'not run: no code the server runs changed' }, server_code_changed: false }));
    check(testsOnly.result.status === 'ready_for_review', `a fix that changes no code the server runs is not asked for them: ${ended(testsOnly)}`);
    // A model that answers no text questions has no gsm8k: its G2 is the task's output comparison, judged as before.
    const images = await run({ ...issue, output_script: '/s/compare.sh' }, {
      'director:setup': () => ({ ...DEFAULTS['director:setup'](), text_model: false }),
      ...round(undefined, { gates: { G2: 'pass: 16 images of c_WP1 in RUN_DIR/outputs/fix-c_WP1 match the base\'s' }, text_model: false }) });
    check(images.result.status === 'ready_for_review', `an output comparison has no scores to give: ${ended(images)}`);
  }],
  ['feature: a verify round that would not fit says what it needs and runs again with it, once; nobody chooses a time', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, failures: [], needs_min: 500 } : { all_pass: true, failures: [] }),
    });
    const limits = r.calls.filter((c) => c.key === 'verify_engineer:verify').map((c) => c.ins.time_limit_min);
    check(eqList(limits, [360, 500]), `the default limit of a long role, then the one asked for: ${limits}`);
    check(!r.keys.includes('investigator:investigate'), 'a round cut short for time is no defect to investigate');
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const short = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'ACC-2', blocking: false }], needs_min: 500 }),
    });
    const calls = short.keys.filter((k) => k === 'verify_engineer:verify').length;
    check(calls === 2 && !short.keys.includes('investigator:investigate'), `more time once only, uninvestigated: ${calls} verify calls`);
    check(short.result.status === 'blocked' && short.result.stopped_at === 'Verify' && short.result.phases.some((p) => p.phase === 'Verify'
      && /needs 500 min; its limit is 500 min \(the limit it asked for\)/.test(p.summary)), `still short: ${short.result.status}`);
    const failing = await run({ mode: 'feature', task: 't', max_investigate_rounds: 0 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2' }], needs_min: 500 }),
    });
    check(failing.keys.filter((k) => k === 'verify_engineer:verify').length === 1, 'a blocking failure is no reason to ask for time');
    const big = await run({ mode: 'feature', task: 't' }, { 'verify_engineer:verify': () => ({ all_pass: false, failures: [], needs_min: 800 }) });
    check(big.keys.filter((k) => k === 'verify_engineer:verify').length === 1 && big.result.phases.some((p) => p.phase === 'Verify'
      && /needs 800 min; its limit is 360 min \(more than 2 times its limit\)/.test(p.summary)), 'a round gets at most twice its limit');
  }],
  ['feature: with stress on, a round is accepted only with G3\'s result: a pass, or a failure the baseline shares, never a G3 that was left out', async () => {
    // G3 runs only when the task asks, and a task that asked is not accepted without it. A round that passes,
    // whichever way, gives G3's result in gates. One that left the gate out, did not run it (an approved spec
    // without a row for it, say) or reports it at odds with its failures has shown nothing of the server: the run
    // stops at Verify, and goes on to no measurement, no review and no pull request.
    const G3 = { mode: 'feature', task: 't', stress: true, client_script: '/s/client.sh' };
    const round = (gates, failures) => ({ 'verify_engineer:verify': () => ({ all_pass: !(failures || []).length, gates, failures: failures || [] }) });
    const atVerify = (r) => r.result.phases.filter((p) => p.phase === 'Verify').map((p) => p.summary);
    const refused = (r) => r.result.status === 'blocked' && r.result.stopped_at === 'Verify' && !r.keys.includes('perf_engineer:perf_eval')
      && !r.keys.includes('reviewer:review') && r.keys.filter((k) => k === 'verify_engineer:verify').length === 1;
    for (const [g3, said] of [[null, 'G3 is not reported'], ['', 'G3 is not reported'], ['not run: not asked', 'G3 is "not run: not asked"'],
      ['not run: the spec has no row for it', 'G3 is "not run: the spec has no row for it"'], ['skipped', 'G3 is "skipped"'],
      // a G3 that failed is a failure of the round, listed as one: a pass of the round over it is at odds with itself
      ['fail on 1a2b3c4: crash at hour 31', 'G3 is "fail on 1a2b3c4: crash at hour 31"'], ['probably passes', 'G3 is "probably passes"'],
      ['ok', 'G3 is "ok"'], ['still running, passing so far at 12 h', 'G3 is "still running, passing so far at 12 h"'],
      ['no failure seen', 'G3 is "no failure seen"'],
      // a word that only begins with the letters is another word: the result begins with the word itself
      ['passable, 49.3 h in', 'G3 is "passable, 49.3 h in"'], ['passthrough of the last round', 'G3 is "passthrough of the last round"']]) {
      const r = await run(G3, round({ G0: 'pass', G2: 'pass', G3: g3 }));
      check(refused(r) && atVerify(r).some((w) => w.startsWith(`stress is on, and the round was accepted without G3's result: ${said}. `)
        && w.endsWith('The workload stress test runs once in a run, and every round after it gives its result with the commit it ran on')),
        `a round accepted with G3 ${JSON.stringify(g3)} is not taken: ${r.result.status} at ${r.result.stopped_at}, ${atVerify(r).slice(-1)}`);
    }
    const none = await run(G3, { 'verify_engineer:verify': () => ({ all_pass: true, gates: null, failures: [] }) });
    check(refused(none), `nor one without gates at all: ${none.result.status} at ${none.result.stopped_at}`);
    // What is taken: a pass with its commit, in the round that ran it or in a later one that reports it; and a
    // failure known_issues holds as the baseline's, which the round lists without blocking and reports as failed.
    // The word is read in any of its forms: two days and more of load are not run again over "passed" or "passing"
    // for "pass".
    for (const g3 of [G3_PASS, 'pass on 1a2b3c4: 49.3 h of 100k in / 1k out at c64; not run on this commit, 5d6e7f8', 'PASS on 1a2b3c4', 'pass',
      'passed on 1a2b3c4: 49.3 h, nothing drifts', 'Passes: 49.3 h of 100k in / 1k out at c64', 'pass: 49.3 h',
      'passing on 1a2b3c4: 49.3 h of 100k in / 1k out at c64, nothing drifts', 'Passing']) {
      const r = await run(G3, round({ G0: 'pass', G2: 'pass', G3: g3 }));
      check(r.result.status === 'ready_for_review', `a round with G3 "${g3}" is accepted: ${r.result.status} at ${r.result.stopped_at}`);
    }
    const known = [{ gate: 'G3', failure_class: 'crash', blocking: false }];
    for (const g3 of ['fail on 1a2b3c4: crash at hour 31, the baseline\'s control at hour 27 (KI-007)', 'failed on 1a2b3c4: crash at hour 31 (KI-007)',
      'Fails as the baseline does (KI-007)', 'failure on 1a2b3c4 (KI-007)', 'FAIL', 'failing on 1a2b3c4 as the baseline does (KI-007)',
      'failures on 1a2b3c4: 3 requests at hour 20, as on the baseline (KI-007)', 'Failing']) {
      const shared = await run(G3, round({ G0: 'pass', G2: 'pass', G3: g3 }, known));
      check(shared.result.status === 'ready_for_review' && atVerify(shared).some((w) => w.includes('missed without blocking: G3')),
        `a G3 that failed as the baseline does ("${g3}") is reported as failed, and does not block: ${shared.result.status}, ${atVerify(shared).slice(-1)}`);
    }
    // Listed as failed and reported as passed, or as nothing, is an answer at odds with itself. So is a result
    // that only begins with the letters of the word.
    for (const g3 of [G3_PASS, 'passed on 1a2b3c4', 'passing on 1a2b3c4', 'not run: not asked', null, 'failover at hour 31 (KI-007)',
      'failsafe engaged at hour 31']) {
      const r = await run(G3, round({ G0: 'pass', G2: 'pass', G3: g3 }, known));
      check(refused(r) && atVerify(r).some((w) => w.includes(', and the round lists it among its failures. ')),
        `a round that lists G3 among its failures and reports it as ${JSON.stringify(g3)} is not taken: ${r.result.status}`);
    }
    // A task that did not ask for G3 is held to none, whatever its round says of it.
    for (const g3 of ['not run: not asked', null, 'fail']) {
      const r = await run({ mode: 'feature', task: 't' }, round({ G0: 'pass', G2: 'pass', G3: g3 }));
      check(r.result.status === 'ready_for_review', `without stress a round with G3 ${JSON.stringify(g3)} is accepted: ${r.result.status}`);
    }
    const verifyDoc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'verify_engineer.md'), 'utf8'), 'verify').replace(/\s+/g, ' ');
    check(verifyDoc.includes('With `stress` on, run it whatever the row for G3 in the spec or in the test plan says: the field decides, and InferPilot '
      + "accepts no round of such a task without G3's result in `gates`")
      && verifyDoc.includes('begins with `pass` or `fail`, the word InferPilot reads of it'),
      'the verify engineer is told that the field decides, what a round must give, and the word its result begins with');
  }],
  ['feature: with stress on, a Verify round with G3 gets the limit it asks for, with no timeout from the user, and the lock\'s idle window follows', async () => {
    // G3 is one test of more than 48 hours, and a round's estimate counts it twice, the run and the control a
    // failure would need: about 6 days, which no multiple of a 6-hour limit reaches. The task asked for G3, so
    // the round gets the limit it asks for, up to 7 days: nobody is asked for agent_timeout_ms to make it work.
    const G3 = { mode: 'feature', task: 't', stress: true, client_script: '/s/client.sh' };
    const asks = (min) => ({
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, failures: [], needs_min: min } : { all_pass: true, failures: [] }) });
    const limitsOf = (r) => r.calls.filter((c) => c.key === 'verify_engineer:verify').map((c) => c.ins.time_limit_min);
    const idleOf = (r) => String(r.calls.find((c) => c.key === 'director:setup').ins.lock_idle_hours);
    const refused = (r, why) => limitsOf(r).length === 1 && r.result.status === 'blocked' && r.result.stopped_at === 'Verify'
      && r.result.phases.some((p) => p.phase === 'Verify' && p.summary.includes(why));
    const six = await run(G3, asks(9210));
    check(eqList(limitsOf(six), [360, 9210]) && six.result.status === 'ready_for_review',
      `the default limit, then the six days and more the round asked for: ${limitsOf(six)}, ${six.result.status}`);
    check(six.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'more_time'
      && p.summary === 'the round needs 9210 min and had 360: run again with a 9210-min limit'), 'the record says what it was given');
    const week = await run(G3, asks(10080));
    check(eqList(limitsOf(week), [360, 10080]), `seven days are the most a round with G3 can have: ${limitsOf(week)}`);
    const more = await run(G3, asks(10081));
    check(refused(more, 'needs 10081 min; its limit is 360 min (more than the 10080 min a round with G3 can have)'),
      `more than that is not given: ${limitsOf(more)}, ${more.result.status}`);
    // Seven days are the whole of it, in a later round too: its limit is then the six days it was given, and twice
    // that is no measure of what it may ask for. A round after a repair that asks for more than seven days is refused.
    const later = (min) => ({ 'verify_engineer:verify': (ins, n) => (n === 1 || n === 3 ? { all_pass: false, failures: [], needs_min: n === 1 ? 9210 : min }
      : n === 2 ? { all_pass: false, left_running: '', failures: [{ gate: 'G2', blocking: true, evidence: 'gsm8k 0.84 against 0.89' }] }
        : { all_pass: true, failures: [] }) });
    const second = await run(G3, later(12000));
    check(eqList(limitsOf(second), [360, 9210, 9210]) && second.result.status === 'blocked' && second.result.stopped_at === 'Verify'
      && second.result.phases.some((p) => p.phase === 'Verify'
        && p.summary.includes('needs 12000 min; its limit is 9210 min (more than the 10080 min a round with G3 can have)')),
      `a later round is held to the seven days as well, not to twice the limit it was given: ${limitsOf(second)}, ${second.result.status}`);
    const within = await run(G3, later(10000));
    check(eqList(limitsOf(within), [360, 9210, 9210, 10000]) && within.result.status === 'ready_for_review',
      `and gets what it asks for within them: ${limitsOf(within)}, ${within.result.status}`);
    // The machine's lock is taken over from a run that wrote nothing for twice its longest call: with G3 that
    // call is the round, so the window is two weeks, and a day for a task without it.
    check(idleOf(six) === '336' && idleOf(await run({ mode: 'feature', task: 't' })) === '24',
      `the lock's idle window covers a round with G3: ${idleOf(six)} h`);
    // Without stress the same request is refused as before: a round gets at most twice its limit.
    const plain = await run({ mode: 'feature', task: 't' }, asks(9210));
    check(refused(plain, 'needs 9210 min; its limit is 360 min (more than 2 times its limit)'),
      `a task that did not ask for G3 gets no such limit: ${limitsOf(plain)}, ${plain.result.status}`);
    // The fields of the gates before G3 are no fields, and give no such limit: a definition that still sets one is
    // read without it.
    const old = await run({ mode: 'feature', task: 't', stability: true, long_context: true }, asks(9210));
    check(refused(old, 'needs 9210 min; its limit is 360 min (more than 2 times its limit)'),
      `a field of the gates before G3 gives a round no days: ${limitsOf(old)}, ${old.result.status}`);
    // A timeout the user gave stays the limit, with stress too: G3 then has to fit in it, and the lock follows it.
    const given = await run({ ...G3, agent_timeout_ms: 7200000 }, asks(9210));
    check(refused(given, 'needs 9210 min; its limit is 120 min (agent_timeout_ms)') && idleOf(given) === '4',
      `a timeout the user gave stays the limit: ${limitsOf(given)}, ${given.result.status}, idle ${idleOf(given)} h`);
  }],
  ['feature: a gate\'s answer InferPilot cannot use goes to a new attempt, a unit gate\'s to the call that finishes it, with a limit of its own, told what the first left', async () => {
    // The first answer of each, 300 ms late, is one InferPilot cannot use.
    const once = (key) => async (ins, n) => {
      if (n > 1) return DEFAULTS[key](ins, n);
      await new Promise((resolve) => setTimeout(resolve, 300));
      return {};
    };
    const keys = ['test_engineer:unit', 'verify_engineer:verify', 'director:spec'];
    const r = await run({ mode: 'feature', task: 't', agent_timeout_ms: 7200000, agent_retries: 2 },
      Object.fromEntries(keys.map((k) => [k, once(k)])), { schemaRetries: 1 });
    for (const key of keys.slice(0, 2)) {
      const [first, again] = r.calls.filter((c) => c.key === key);
      // A unit gate is not asked again blind either: its answer goes to the call that finishes the gate.
      const unit = key === 'test_engineer:unit';
      check(first && again && !first.prompt.includes('This is attempt') && !again.prompt.includes('An earlier session of this same request')
        && (unit ? !again.prompt.includes('This is attempt') && String(again.ins.incomplete || '').includes('returned no answer')
          : again.prompt.includes('This is attempt 2: an earlier attempt of this call failed and may have left work behind')),
        `${key}: not asked again by the engine but by ${unit ? 'the call that finishes the gate, told the first returned no answer'
          : 'the call\'s next attempt, which checks first what the one before left'}`);
      check(first && again && again.ins.time_limit_min === 120
        && Date.parse(again.ins.deadline_utc) - Date.parse(first.ins.deadline_utc) >= 250,
        `${key}: with a limit of its own: ${first && first.ins.deadline_utc} then ${again && again.ins.deadline_utc}`);
    }
    const [spec, specAgain] = r.calls.filter((c) => c.key === 'director:spec');
    check(spec && specAgain && specAgain.prompt.startsWith(spec.prompt) && specAgain.prompt.includes('An earlier session of this same request')
      && specAgain.prompt.includes('never start a second server'),
      'a role the engine asks again is told that the session before may have left work behind');
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
  }],
  ['feature: a gate with no answer from any attempt leaves its package and its GPUs to a human, as one that timed out does', async () => {
    const lead = { title: 'tokenizer test fails on main', observed: '3/3 KeyError', reproduce: 'pytest test_tokenizer.py' };
    const leading = (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
      unit_test_cmd: 'pytest -q t.py', leads: [lead] });
    const unit = await run({ mode: 'feature', task: 't', confirm_leads: true },
      { 'implementer:implement': leading, 'test_engineer:unit': () => ({}) });
    const impl = unit.keys.filter((k) => k.startsWith('implementer:'));
    check(unit.result.status === 'blocked' && impl.length === 1 && impl[0] === 'implementer:implement',
      `a unit gate with no answer gets no further round and no rollback: ${impl}`);
    const usp = unit.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(usp && usp.ins.confirm_leads === false && (usp.ins.confirm_skipped || []).includes('the unit gate of WP1 may have left runs going')
      && (unit.result.next.user || []).some((u) => u.includes('the unit gate of WP1 has no result')
        && u.includes('returned no answer') && u.includes('commit c_WP1 stays in the worktree')),
      `no lead is checked on its GPUs, and a human is told to stop what it left: ${JSON.stringify(usp && usp.ins.confirm_skipped)}`);
    check(unit.keys.filter((k) => k === 'test_engineer:unit').length === 2, 'the gate went to the call that finishes it first, and no further');
    const ver = await run({ mode: 'feature', task: 't', confirm_leads: true },
      { 'implementer:implement': leading, 'verify_engineer:verify': () => ({}) });
    const vsp = ver.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(ver.result.status === 'blocked' && vsp && vsp.ins.confirm_leads === false
      && (vsp.ins.confirm_skipped || []).includes('Verify round 0 may have left its servers running')
      && (ver.result.next.user || []).some((u) => u.includes('Verify round 0 returned no answer and may have left its servers running')),
      `nor after a Verify round with no answer: ${ver.result.status} ${JSON.stringify(vsp && vsp.ins.confirm_skipped)}`);
  }],
  ['kernel: an integration whose unit gate has no answer stops the run before Verify, its commit kept', async () => {
    const r = await run({ mode: 'feature', task: 't', ...CMD }, { ...withKernelHandoff('decode hot path'),
      'test_engineer:unit': (ins) => (ins.work_package.id === 'K-K-WP1' ? {} : DEFAULTS['test_engineer:unit'](ins)) });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('verify_engineer:verify') && !r.keys.includes('implementer:rollback'), 'no Verify of an unverified kernel, and no rollback');
    check(r.result.handoffs[0].status === 'integration_held' && r.result.handoffs[0].commit === 'c_K-K-WP1',
      `handoff ${JSON.stringify(r.result.handoffs[0])}`);
  }],
  ['kernel: the hand-offs after one whose integration is held are recorded, not left without a status', async () => {
    const plan = { 'architect:perf_plan': () => ({ work_packages: [], handoffs: [
      { id: 'O2', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O2/op_spec.md` },
      { id: 'O4', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O4/op_spec.md` }], perf_claim: '-6% TPOT', gate_ok: true }) };
    const r = await run({ mode: 'perf', task: 'p', ...CMD }, { ...plan,
      'test_engineer:unit': (ins) => (ins.work_package.id === 'K-O2' ? {} : DEFAULTS['test_engineer:unit'](ins)) });
    const byId = Object.fromEntries(r.result.handoffs.map((h) => [h.id, h.status]));
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(byId.O2 === 'integration_held' && byId.O4 === 'recorded', `statuses ${JSON.stringify(byId)}`);
    check(r.keys.filter((k) => k === 'kernel_liaison:package').length === 1, 'the back end is not run on a hand-off after the held one');
    check(r.result.phases.some((p) => p.phase === 'Kernel' && /O4 recorded, not run/.test(p.summary)),
      `the Kernel phase says so: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Kernel'))}`);
  }],
  ['kernel: a hand-off an integration raised is recorded too when one is held, not only those the stage began with', async () => {
    const plan = { 'architect:perf_plan': () => ({ work_packages: [], handoffs: [
      { id: 'O2', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O2/op_spec.md` },
      { id: 'O4', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O4/op_spec.md` }], perf_claim: '-6% TPOT', gate_ok: true }) };
    const r = await run({ mode: 'perf', task: 'p', ...CMD }, { ...plan,
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py',
        kernel_handoff: { op_spec_path: `${RUN}/handoffs/K-${ins.work_package.id}/op_spec.md`, test_cmd: 'pytest k.py', plug_in: 'x.py:f', reason: 'hot op' } }),
      'test_engineer:unit': (ins) => (ins.work_package.id === 'K-O4' ? {} : DEFAULTS['test_engineer:unit'](ins)) });
    const byId = Object.fromEntries(r.result.handoffs.map((h) => [h.id, h.status]));
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(byId.O2 === 'integrated' && byId.O4 === 'integration_held', `statuses ${JSON.stringify(byId)}`);
    check(byId['K-K-O2'] === 'recorded' && byId['K-K-O4'] === 'recorded',
      `the one an earlier integration raised and the held one's own: ${JSON.stringify(byId)}`);
    check(r.result.handoffs.every((h) => h.status), `none is left without a status: ${JSON.stringify(byId)}`);
    check(r.keys.filter((k) => k === 'kernel_liaison:package').length === 2, 'the back end is not run on them');
    check(r.result.phases.some((p) => p.phase === 'Kernel' && /K-K-O2, K-K-O4 recorded, not run/.test(p.summary)),
      `the Kernel phase names them: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Kernel'))}`);
  }],
  ['kernel: an integration whose unit gate has no answer stops the run also from a Verify fix, a review change or a kernel retry', async () => {
    const heldFor = (id) => (ins) => (ins.work_package.id === id ? {} : DEFAULTS['test_engineer:unit'](ins));
    const handoffFrom = (id) => (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py',
      kernel_handoff: ins.work_package.id === id ? { op_spec_path: `${RUN}/handoffs/K-${id}/op_spec.md`, test_cmd: 'pytest k.py', plug_in: 'x.py:f', reason: 'hot op' } : null });
    const verifies = (r) => r.keys.filter((k) => k === 'verify_engineer:verify').length;
    const fix = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': handoffFrom('FIX1'),
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2' }] }),
      'test_engineer:unit': heldFor('K-K-FIX1'),
    });
    check(fix.result.status === 'blocked' && verifies(fix) === 1 && !fix.keys.includes('implementer:rollback')
      && fix.result.handoffs[0].status === 'integration_held', `a Verify fix's kernel: Verify ran ${verifies(fix)} time(s), ${JSON.stringify(fix.result.handoffs)}`);
    check(fix.result.stopped_at === 'Kernel' && fix.result.next.say.includes(' at Kernel'),
      `a Verify fix's kernel stops the run at Kernel: ${fix.result.stopped_at}; ${fix.result.next.say}`);
    const review = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': handoffFrom('RV1'),
      'reviewer:review': (ins, n) => (n === 1
        ? { verdict: 'changes_requested', findings: [{ severity: 'major', where: 'x.py:1', issue: 'slow' }], work_packages: [WP('RV1')], review_path: `${RUN}/review.md` }
        : { verdict: 'approve', findings: [], review_path: `${RUN}/review.md` }),
      'test_engineer:unit': heldFor('K-K-RV1'),
    });
    check(review.result.status === 'blocked' && review.result.stopped_at === 'Kernel' && verifies(review) === 1,
      `a review change's kernel: ${review.result.status} at ${review.result.stopped_at}, Verify ran ${verifies(review)} time(s)`);
    const afterReview = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': handoffFrom('FIX1'),
      'reviewer:review': () => ({ verdict: 'changes_requested', findings: [{ severity: 'major', where: 'x.py:1', issue: 'slow' }],
        work_packages: [WP('RV1')], review_path: `${RUN}/review.md` }),
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: true, failures: [] } : { all_pass: false, failures: [{ gate: 'G2' }] }),
      'test_engineer:unit': heldFor('K-K-FIX1'),
    });
    check(afterReview.result.status === 'blocked' && afterReview.result.stopped_at === 'Kernel' && verifies(afterReview) === 2,
      `the kernel of a Verify fix after a review change: ${afterReview.result.status} at ${afterReview.result.stopped_at}, Verify ran ${verifies(afterReview)} time(s)`);
    let kernelGates = 0;
    let kernelCommits = 0;
    const implement = withKernelHandoff('decode hot path')['implementer:implement'];
    const retry = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': (ins) => ({ ...implement(ins),
        ...(ins.work_package.id === 'K-K-WP1' && ++kernelCommits > 1 ? { commit: 'c_K-K-WP1_retry' } : {}) }),
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G3' }] }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'G3 needle' }),
      'test_engineer:unit': (ins) => heldFor(ins.work_package.id === 'K-K-WP1' && ++kernelGates > 1 ? 'K-K-WP1' : '')(ins),
    });
    check(retry.result.status === 'blocked' && verifies(retry) === 1 && retry.result.handoffs[0].status === 'integration_held'
      && retry.keys.filter((k) => k === 'implementer:rollback').length === 1,
      `a kernel handed back: Verify ran ${verifies(retry)} time(s), ${JSON.stringify(retry.result.handoffs[0])}`);
    check(retry.result.handoffs[0].commit === 'c_K-K-WP1_retry',
      `the held hand-off names the commit left on the branch, not the reverted one: ${retry.result.handoffs[0].commit}`);
    check(retry.result.stopped_at === 'Kernel', `a kernel handed back stops the run at Kernel: ${retry.result.stopped_at}`);
  }],
  ['feature: a timeout the user gave stays the verify limit; a round that needs more stops the run with how long it needs', async () => {
    const r = await run({ mode: 'feature', task: 't', agent_timeout_ms: 7200000 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [], needs_min: 500 }),
    });
    const ver = r.calls.filter((c) => c.key === 'verify_engineer:verify');
    check(ver.length === 1 && ver[0].ins.time_limit_min === 120, `one call, told 120 min: ${ver.map((c) => c.ins.time_limit_min)}`);
    const unit = r.calls.find((c) => c.key === 'test_engineer:unit');
    check(unit && unit.ins.time_limit_min === 120, `the test engineer is told its limit too: ${unit && unit.ins.time_limit_min}`);
    const ends = unit && Date.parse(unit.ins.deadline_utc);
    check(Math.abs(ends - (unit.at + 120 * 60000)) < 5000, `and the moment it ends: ${unit && unit.ins.deadline_utc}`);
    const unlimited = await run({ mode: 'feature', task: 't', agent_timeout_ms: 0 });
    check(unlimited.calls.filter((c) => /^(test|verify)_engineer:(unit|verify)$/.test(c.key)).every((c) => !('deadline_utc' in c.ins)),
      'no limit, no deadline');
    const unitDoc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'test_engineer.md'), 'utf8'), 'unit').replace(/\s+/g, ' ');
    check(unitDoc.includes('a quarter of `time_limit_min`, at most 15 minutes, before `deadline_utc`')
      && unitDoc.includes('A check still running at the reserve is not waited for, and not failed: it goes to `incomplete` (below) '
        + 'and runs on, with the server it uses, for the call that finishes the gate'),
      'the reserve fits a short limit, and a check still running when it starts is left to the call that finishes the gate, not waited for');
    check(unitDoc.includes('poll each server until it is up, each run that ends by itself (a suite, a driver) until it has its exit '
      + 'status (`<log>.exit`), and every check until it has its result')
      && unitDoc.includes('A run whose status is not 0, or whose wrapper is gone without one, fails its check, whatever results it wrote'),
      'the gate waits for a server to be up and for each run\'s exit status; a run that exits otherwise than 0, or with none, fails its check');
    check(unitDoc.includes('a control of step 3, which must fail, runs from a driver that exits 0 only when the test fails the way it should')
      && unitDoc.includes('A server stopped once the checks that use it are done has failed nothing'),
      'neither a control that must fail nor a server stopped when its checks are done fails the gate');
    check(unitDoc.includes('Before you return, whatever the gate\'s result, stop every server and run this call started, '
      + 'all in one command, `python3 <inferpilot_dir>/scripts/stop_launch.py <log>...` (`env_hygiene.md`, *Servers*, Killing), until it exits 0')
      && unitDoc.includes('One you cannot stop fails the gate'),
      'the test engineer stops what it started before every return, and a gate whose runs cannot be stopped fails');
    const verifyDoc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'verify_engineer.md'), 'utf8'), 'verify').replace(/\s+/g, ' ');
    check(verifyDoc.includes('30 minutes before `deadline_utc`') && unitDoc.includes('count from the deadline'),
      'both engineers count from the deadline');
    check(verifyDoc.includes('Before you return, whatever the round\'s result, `needs_min` included, stop every server and suite '
      + 'this round started, all in one command, `python3 <inferpilot_dir>/scripts/stop_launch.py <log>...`')
      && verifyDoc.includes('a round asked for again after `needs_min` starts at once, with no GPU check before it'),
      'the verify engineer stops what it started before every return, a round that asks for more time too');
    check(unitDoc.includes('for stopping what the call started, the ledger and the answer')
      && unitDoc.includes('with a reserve under 90 seconds, give it a third of the reserve')
      && verifyDoc.includes('with less than 90 seconds to `deadline_utc`, give it a third of them'),
      'the reserve covers the stop, and a short one gives the stop a grace that fits it');
    const freed = (doc, call) => doc.includes('Its exit 0 is confirmed on the GPUs, `python3 <inferpilot_dir>/scripts/gpu_status.py '
      + `--check <gpu_ids>\` before the ${call}'s first launch and again after the stop (*Killing*): a GPU idle before and in use `
      + `after is one the ${call} still holds`);
    check(freed(unitDoc, 'call') && unitDoc.includes('and so does a GPU the call still holds: `failure_summary` names it')
      && freed(verifyDoc, 'round') && verifyDoc.includes('`left_running` names one you cannot stop, and a GPU the round still holds')
      && verifyDoc.includes('say one or the other in every answer') && unitDoc.includes('`left_running` says what is left and where'),
      'a stop that exits 0 is confirmed on the GPUs: one idle before the first launch and in use after the stop fails the gate, and is '
      + 'named in a field of its own');
    check(unitDoc.includes('with `container` set, launched, polled and stopped in that container')
      && verifyDoc.includes('with `container` set, launched, polled and stopped in that container'),
      'with a container, both engineers launch, poll and stop there');
    check(r.result.status === 'blocked' && r.result.phases.some((p) => p.phase === 'Verify'
      && /needs 500 min; its limit is 120 min \(agent_timeout_ms\)/.test(p.summary)), `status ${r.result.status}`);
    const told = async (ms) => (await run({ mode: 'feature', task: 't', agent_timeout_ms: ms })).calls
      .find((c) => c.key === 'verify_engineer:verify').ins.time_limit_min;
    check(await told(0) === 0 && await told(20000) === 1, 'no limit reads 0, and a short one never does');
    const quick = (await run({ mode: 'feature', task: 't', agent_timeout_ms: 10000 })).calls.find((c) => c.key === 'test_engineer:unit');
    check(quick && quick.ins.time_limit_min === 0.17,
      `a unit limit under a minute is told as it is, so that its reserve starts within it: ${quick && quick.ins.time_limit_min}`);
  }],
  ['feature: when the task\'s client does not run the source\'s scenarios, the run stops at Spec and asks; nothing is built', async () => {
    const gap = "vLLM's PR measured 256-token answers at concurrency 1; the task's client runs 8k in / 1k out.";
    const fallback = `${RUN}/scripts/fallback_client.sh`;
    const spec = (extra) => () => ({ spec_path: `${RUN}/feature_spec.md`, gates_measurable: true, perf_claim: '+30% output tok/s', workload_gap: gap, ...extra });
    const r = await run({ mode: 'feature', task: 't', workload: '8k/1k c64', client_script: '/s/client.sh' },
      { 'director:spec': spec({ fallback_client: fallback }) });
    check(r.result.status === 'needs_input' && r.result.stopped_at === 'Spec', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('analyst:recon') && !r.keys.includes('implementer:implement') && r.keys.includes('director:report'),
      `nothing built, the run directory reported: ${r.keys}`);
    const n = r.result.next || {};
    const q = (n.ask || [])[0] || {};
    check(q.field === 'client_script' && String(q.question).startsWith(gap) && eqList(q.options, [fallback]), `the question: ${JSON.stringify(q)}`);
    check(n.rerun_with && n.rerun_with.client_script === '' && 'client_script' in (n.rerun_with.answers || {}),
      `the answer replaces the task's client: ${JSON.stringify(n.rerun_with)}`);
    const taken = await run({ mode: 'feature', task: 't', exp_root: path.dirname(RUN), client_script: fallback }, { 'director:spec': spec({}) });
    const perf = taken.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(taken.result.status === 'ready_for_review' && perf && /^no gain is claimed: no slower than the baseline/.test(perf.ins.claim),
      `on InferPilot's own client, once taken, the source's gain is not the claim, and G5 judges that the feature is no slower: ${
        taken.result.status}, claim ${perf && perf.ins.claim}`);
    check(/G5 judges there only that the feature is no slower than the baseline/.test(n.say),
      `the question says what InferPilot's client is judged on: ${n.say}`);
  }],
  ['feature: G5 judges every feature: the gain it claims, and where it claims none, that it is no slower than the baseline', async () => {
    const noGain = (claim) => ({ 'director:spec': () => ({ spec_path: `${RUN}/feature_spec.md`, gates_measurable: true, perf_claim: claim }) });
    const measured = (out) => ({ 'perf_engineer:perf_eval': () => ({ claim_reproduced: true, held_out_ok: true, guards_ok: true,
      workload_unchanged: true, path_ok: true, ...out }) });
    const NO_SLOWER = /^no gain is claimed: no slower than the baseline beyond the noise band, on the run's client$/;
    for (const claim of ['', '  ']) {
      const ok = await run({ mode: 'feature', task: 't' }, { ...noGain(claim), ...measured({}) });
      const pe = ok.calls.find((c) => c.key === 'perf_engineer:perf_eval');
      check(ok.result.status === 'ready_for_review' && pe && NO_SLOWER.test(pe.ins.claim),
        `a feature that claims no gain (${JSON.stringify(claim)}) is measured, and what G5 judges is that it is no slower: ${
          ok.result.status}, ${JSON.stringify(pe && pe.ins.claim)}`);
      const rv = ok.calls.find((c) => c.key === 'reviewer:review');
      check(rv && pe && rv.ins.claim === pe.ins.claim, `the reviewer reads the same claim: ${JSON.stringify(rv && rv.ins.claim)}`);
    }
    const slower = await run({ mode: 'feature', task: 't' },
      { ...noGain(''), ...measured({ claim_reproduced: false, summary: '-4% output tok/s; the noise band is 1%' }) });
    check(slower.result.status === 'blocked' && slower.result.stopped_at === 'Performance'
      && !slower.keys.includes('implementer:rollback') && !slower.keys.includes('reviewer:review'),
    `a feature that is slower than the baseline stops at Performance, for a human, and nothing is rolled back: ${
      slower.result.status} at ${slower.result.stopped_at}`);
    check(slower.result.phases.some((p) => p.phase === 'Performance' && p.verdict === 'fail' && p.summary.includes('-4% output tok/s')),
      'the result says by how much');
    const heldOut = await run({ mode: 'feature', task: 't', held_out: true }, { ...noGain(''), ...measured({ held_out_ok: false }) });
    check(heldOut.result.status === 'blocked' && heldOut.result.stopped_at === 'Performance'
      && heldOut.result.phases.some((p) => p.phase === 'Performance' && p.summary.includes('the claim does not hold at the held-out operating point')),
    `with held_out on, no slowdown holds at the held-out point too: ${heldOut.result.status}`);
    // What lets a fix go unmeasured or unjudged (G5 for a fix) is no way out for a feature, which always has a baseline.
    const asAFix = await run({ mode: 'feature', task: 't' }, { ...noGain(''), ...measured({ claim_reproduced: false, no_baseline: 'the base does not start' }),
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: false }) });
    check(asAFix.result.status === 'blocked' && asAFix.result.stopped_at === 'Performance' && asAFix.keys.includes('perf_engineer:perf_eval'),
      `a feature is measured and judged whatever a role says of its diff or its baseline: ${asAFix.result.status} at ${asAFix.result.stopped_at}`);
    const gain = await run({ mode: 'feature', task: 't' });
    const gp = gain.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(gain.result.status === 'ready_for_review' && gp && gp.ins.claim === '+20% output tok/s at equal HBM',
      `a claimed gain stays the claim: ${JSON.stringify(gp && gp.ins.claim)}`);
    // A cost the user stated is no number of the source's: it stays the claim on InferPilot's client, where a gain never is.
    const BOUND = 'at most 5% below the baseline output tok/s (goal)';
    const stated = (cost) => ({ 'director:spec': () => ({ spec_path: `${RUN}/feature_spec.md`, gates_measurable: true,
      perf_claim: BOUND, ...(cost == null ? {} : { perf_cost: cost }) }) });
    const ours = { mode: 'feature', task: 't', client_script: 'template', workload: '{"isl":8000,"osl":1000,"conc":32}' };
    const rendered = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }) };
    const claimed = async (args, answers) => ((await run(args, { ...rendered, ...measured({}), ...answers })).calls
      .find((c) => c.key === 'perf_engineer:perf_eval') || { ins: {} }).ins.claim;
    check(await claimed(ours, stated(true)) === BOUND, 'a cost the user stated stays the claim on InferPilot\'s client');
    check(NO_SLOWER.test(await claimed(ours, stated(false))) && NO_SLOWER.test(await claimed(ours, stated(null))),
      'a claim that is not marked as one is a gain, never claimed there');
    check(await claimed({ mode: 'feature', task: 't' }, stated(true)) === BOUND, 'and on the task\'s own client, as any claim is');
    const approvedCost = { 'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: true,
      perf_claim: BOUND, perf_cost: true, g3_criterion: false }) };
    check(await claimed({ ...ours, resume_from: 'implement', run_dir: RUN }, approvedCost) === BOUND,
      'a resumed run keeps it, from the approved design');
    // A design a human approved carries its claim: a resumed run judges an empty one the same way.
    const resumed = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN }, {
      'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: true, perf_claim: '', g3_criterion: false }),
      ...measured({ claim_reproduced: false }),
    });
    const rp = resumed.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(resumed.result.status === 'blocked' && resumed.result.stopped_at === 'Performance' && rp && NO_SLOWER.test(rp.ins.claim),
      `a resumed run whose design claims no gain is judged the same way: ${resumed.result.status}, ${JSON.stringify(rp && rp.ins.claim)}`);
    // After a review's change Performance runs again, on the same claim.
    const again = await run({ mode: 'feature', task: 't' }, {
      ...noGain(''), ...measured({}),
      'reviewer:review': (ins, n) => (n === 1
        ? { verdict: 'changes_requested', findings: [{ severity: 'major', issue: 'x' }], work_packages: [WP('R1')], review_path: `${RUN}/review.md` }
        : { verdict: 'approve', findings: [], review_path: `${RUN}/review.md` }),
    });
    const evals = again.calls.filter((c) => c.key === 'perf_engineer:perf_eval');
    check(again.result.status === 'ready_for_review' && evals.length === 2 && evals.every((c) => NO_SLOWER.test(c.ins.claim)),
      `a review's change is measured again on the same claim: ${again.result.status}, ${evals.length} measurement(s)`);
  }],
  ['feature: with auto_approve_design false, L3 waits for a human-approved design', async () => {
    const r = await run({ mode: 'feature', task: 't', auto_approve_design: false }, {
      'analyst:recon': () => ({ design_path: `${RUN}/design.md`, unmapped: [], level: 'L3', gap_type: 'framework-only' }),
    });
    check(r.result.status === 'awaiting_design_review' && r.result.stopped_at === 'Design', `status ${r.result.status}`);
    check(!r.keys.includes('implementer:implement'), 'no implementation before review');
  }],
  ['feature: stop_after Design', async () => {
    const r = await run({ mode: 'feature', task: 't', stop_after: 'Design' });
    check(r.result.status === 'stopped' && r.result.stopped_at === 'Design', `status ${r.result.status}`);
  }],
  ['feature: a flagged design goes on by default; auto_approve_design false makes it wait', async () => {
    const flagged = {
      'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: true,
        needs_human_review: true, perf_claim: '+20% output tok/s at equal HBM', summary: 'S4 path decision' }),
    };
    const r = await run({ mode: 'feature', task: 't' }, flagged);
    check(r.result.status === 'ready_for_review' && r.keys.includes('implementer:implement'), `status ${r.result.status}`);
    const d = r.result.phases.find((p) => p.phase === 'Design' && p.verdict === 'auto_approved');
    check(d && d.summary.includes('the architect asked for a human review') && d.summary.includes('S4 path decision'),
      `the auto-approval is on record: ${JSON.stringify(d)}`);
    for (const off of [false, 'false']) {
      const waits = await run({ mode: 'feature', task: 't', auto_approve_design: off }, flagged);
      check(waits.result.status === 'awaiting_design_review' && !waits.keys.includes('implementer:implement'),
        `auto_approve_design=${JSON.stringify(off)}: a flagged design waits: ${waits.result.status}`);
    }
    const l3 = await run({ mode: 'feature', task: 't' }, {
      'analyst:recon': () => ({ design_path: `${RUN}/design.md`, unmapped: [], level: 'L3', gap_type: 'framework-only' }),
    });
    check(l3.result.status === 'ready_for_review'
      && l3.result.phases.some((p) => p.verdict === 'auto_approved' && p.summary.includes('L3 work')), `L3: ${l3.result.status}`);
    const stop = await run({ mode: 'feature', task: 't', stop_after: 'Design' }, flagged);
    check(stop.result.status === 'stopped' && stop.result.stopped_at === 'Design', `stop_after still stops: ${stop.result.status}`);
    const plain = await run({ mode: 'feature', task: 't' });
    check(!plain.result.phases.some((p) => p.verdict === 'auto_approved'), 'a design that needs no review is not marked');
  }],
  ['feature: resume_from implement after review', async () => {
    const r = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(!r.keys.includes('director:spec') && !r.keys.includes('analyst:recon'), 'spec and recon skipped');
    const d = r.calls.find((c) => c.key === 'architect:design');
    check(d && d.ins.approved_design === true, 'architect told the design is approved');
    const pe = r.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(pe && pe.ins.claim === '+20% output tok/s at equal HBM', `the resumed run measures the claim: ${pe && pe.ins.claim}`);
    const noClaim = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN }, {
      'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: true }),
    });
    check(noClaim.result.status === 'blocked' && noClaim.result.stopped_at === 'Design', `a design that does not state its claim: ${noClaim.result.status}`);
    // What a human approved is what the run verifies. A spec or a test plan written for the gates before G3 (G3 as
    // the task's long-context test, a row for G4) has criteria the run no longer verifies: the architect names
    // them, and the run stops at Design, before it implements against them, for a human to bring them to the
    // gates as they are and approve them again. With stress on or off, and whatever the architect says of the
    // packages: they are sound, and the criteria are not the run's.
    const rows = ['feature_spec.md: | G3 long context | the task\'s long_context_script |', 'design.md: | G4 stability | soak, 2 h |'];
    for (const [stress, ok] of [[true, true], [false, true], [true, false]]) {
      const legacy = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN, stress }, {
        'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: ok, perf_claim: '+20% output tok/s at equal HBM',
          legacy_gates: rows, g3_criterion: false }),
      });
      const at = legacy.result.phases.find((p) => p.phase === 'Design') || {};
      check(legacy.result.status === 'blocked' && legacy.result.stopped_at === 'Design' && !legacy.keys.includes('implementer:implement')
        && !legacy.keys.includes('verify_engineer:verify'),
        `criteria approved for the gates before G3 are not implemented against (stress ${stress}, gate_ok ${ok}): ${legacy.result.status} at ${legacy.result.stopped_at}`);
      check(at.verdict === 'fail' && rows.every((row) => at.summary.includes(row)) && at.summary.includes('there is no G4')
        && at.summary.includes('Bring the criteria of the spec and the test plan of the design to the gates as they are, approve them again, and resume. '
          + `The spec: ${RUN}/feature_spec.md; the design: ${RUN}/design.md.`),
        `the stop names the rows and what a human does with them: ${at.summary}`);
      check(legacy.result.next.say.startsWith('Blocked at Design: the approved design has criteria for gates the run no longer has'),
        `and the result says it first: ${legacy.result.next.say}`);
      const reported = legacy.calls.find((c) => c.key === 'director:report');
      check(eqList(legacy.result.legacy_gates, rows) && reported && eqList(reported.ins.legacy_gates, rows),
        `the rows are in the result and go to the report: ${JSON.stringify(legacy.result.legacy_gates)}`);
    }
    // A note keeps 600 characters, and the rows of a spec are long (the template's own were). What a human does
    // comes first and is never cut; the rows are whole in the result and for the report, whatever the note holds.
    const long = ['feature_spec.md: | G3 long context (only with `long_context` on; else `not run: not asked`) | ' + 'the task\'s `long_context_script` at two or more concurrencies, '.repeat(6) + '| pass rate |',
      'feature_spec.md: | G4 stability (only with `stability` on; else `not run: not asked`) | ' + 'the run\'s `client_script` run back to back for more than 48 hours, '.repeat(6) + '| no crash |'];
    const cut = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN }, {
      'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: false, perf_claim: '', legacy_gates: long, g3_criterion: false }),
    });
    const cutAt = cut.result.phases.find((p) => p.phase === 'Design') || {};
    check(long.join('; ').length > 800 && cutAt.summary.length === 600
      && cutAt.summary.includes('approve them again, and resume.') && cutAt.summary.includes(`the design: ${RUN}/design.md.`)
      && cut.result.next.say.includes('approve them again, and resume.'),
      `rows longer than a note do not cut what a human does: ${cutAt.summary}`);
    check(eqList(cut.result.legacy_gates, long) && eqList(cut.calls.find((c) => c.key === 'director:report').ins.legacy_gates, long),
      'and the rows stay whole in the result and for the report');
    const plainResume = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN });
    check(!('legacy_gates' in plainResume.result), 'a design without such a row has no such field in its result');
    // A design without such a row goes on as before: an empty list, or blanks, name no row.
    for (const legacyGates of [[], ['', '  '], undefined]) {
      const fine = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN, stress: true }, {
        'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: true, perf_claim: '+20% output tok/s at equal HBM',
          g3_criterion: true, ...(legacyGates ? { legacy_gates: legacyGates } : {}) }),
      });
      check(fine.result.status === 'ready_for_review' && fine.keys.includes('implementer:implement'),
        `a design with no row of the gates before G3 is implemented: ${JSON.stringify(legacyGates)}, ${fine.result.status}`);
    }
    // What a human approved is what the run verifies, G3 too: the architect says whether the approved spec has G3,
    // the workload stress test, as a criterion, and the run holds that against its own stress. A criterion that
    // stress off would leave out (the field dropped from the resumed call, an Intake that read the request another
    // way, criteria brought over from the two gates beside an answer that the gate is off) stops the run at
    // Design, before anything is implemented: Verify would report the approved test as not asked.
    const approvedWith = (criterion, more) => ({ 'architect:design': () => ({ design_path: `${RUN}/design.md`, work_packages: [WP('WP1')], gate_ok: true,
      perf_claim: '+20% output tok/s at equal HBM', ...(criterion === undefined ? {} : { g3_criterion: criterion }), ...more }) });
    const resumeArgs = { mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN };
    for (const off of [{}, { stress: false }, { stress: 'false' }, { stress: '' }]) {
      const skipped = await run({ ...resumeArgs, ...off }, approvedWith(true));
      const at = skipped.result.phases.find((p) => p.phase === 'Design') || {};
      check(skipped.result.status === 'blocked' && skipped.result.stopped_at === 'Design' && !skipped.keys.includes('implementer:implement')
        && !skipped.keys.includes('verify_engineer:verify'),
        `an approved G3 that stress ${JSON.stringify(off)} would leave out stops the run at Design: ${skipped.result.status} at ${skipped.result.stopped_at}`);
      check(at.verdict === 'fail' && at.summary === 'the approved design has G3, the workload stress test, as a criterion, in its spec or in its test plan, '
        + 'and stress is off in this run: Verify would not run the test, and would report it as not asked. Run again with stress: true, or bring the rows of '
        + `G3 to "not run: not asked" and approve them again: ${RUN}/feature_spec.md, ${RUN}/design.md`
        && skipped.result.next.say.startsWith('Blocked at Design: the approved design has G3, the workload stress test, as a criterion'),
        `the stop says what was approved, what the run would do, and the two ways on: ${at.summary}`);
    }
    // With stress on and the criterion approved, the run goes on and Verify runs the gate.
    const both = await run({ ...resumeArgs, stress: true }, approvedWith(true));
    const bothAt = both.result.phases.find((p) => p.phase === 'Design') || {};
    const bothVerify = both.calls.find((c) => c.key === 'verify_engineer:verify');
    check(both.result.status === 'ready_for_review' && bothVerify && bothVerify.ins.stress === true
      && bothAt.verdict === 'approved' && bothAt.summary === '1 work package(s) from the approved design',
      `a criterion and stress that agree go on: ${both.result.status}, ${bothAt.summary}`);
    // The other way round the user's word decides, as everywhere: stress is on, so G3 runs, and the phase says
    // that the approved spec has no criterion for it. With neither, nothing is said.
    const unapproved = await run({ ...resumeArgs, stress: true }, approvedWith(false));
    const unapprovedAt = unapproved.result.phases.find((p) => p.phase === 'Design') || {};
    const unapprovedVerify = unapproved.calls.find((c) => c.key === 'verify_engineer:verify');
    check(unapproved.result.status === 'ready_for_review' && unapprovedVerify && unapprovedVerify.ins.stress === true
      && unapprovedAt.verdict === 'approved' && unapprovedAt.summary === '1 work package(s) from the approved design; stress is on, and neither the '
        + 'approved spec nor the test plan has a criterion for G3: the test runs on the word of this run, and is judged as validation_doctrine.md has it',
      `stress on without an approved criterion runs G3 on the run's word, and says so: ${unapproved.result.status}, ${unapprovedAt.summary}`);
    const neither = await run(resumeArgs, approvedWith(false));
    const neitherAt = neither.result.phases.find((p) => p.phase === 'Design') || {};
    check(neither.result.status === 'ready_for_review' && neitherAt.summary === '1 work package(s) from the approved design',
      `no criterion and no stress go on without a word: ${neither.result.status}, ${neitherAt.summary}`);
    // An architect that does not say what the spec has of G3 is asked again: its silence is not taken for a no,
    // which would let an approved test be left out. One that never says leaves the run without a design.
    let asked = 0;
    const again = await run(resumeArgs, { 'architect:design': () => {
      asked += 1;
      return approvedWith(asked === 1 ? undefined : true)['architect:design']();
    } }, { schemaRetries: 1 });
    check(asked === 2 && again.result.status === 'blocked' && again.result.stopped_at === 'Design'
      && (again.result.phases.find((p) => p.phase === 'Design') || {}).summary.startsWith('the approved design has G3'),
      `an answer without the word is asked for again, and the word then decides: asked ${asked} time(s), ${again.result.status}`);
    const silent = await run({ ...resumeArgs, stress: true }, approvedWith(undefined));
    check(silent.result.status === 'blocked' && silent.result.stopped_at === 'Design' && !silent.keys.includes('implementer:implement'),
      `an architect that never says is no approved design to go on from: ${silent.result.status} at ${silent.result.stopped_at}`);
    // A design made in this run has its spec from this run's stress, and its answer needs no such word.
    const fresh = await run({ mode: 'feature', task: 't', stress: true }, approvedWith(undefined));
    check(fresh.result.status === 'ready_for_review', `a design of this run is not asked for it: ${fresh.result.status}`);
    const doc = readFileSync(path.join(INFERPILOT, 'roles', 'architect.md'), 'utf8').replace(/\s+/g, ' ');
    check(doc.includes('has criteria the run no longer verifies: G3 as the task\'s long-context test, a row for G4')
      && doc.includes('return each such row in `legacy_gates`, as it is written there, with `gate_ok` false')
      && doc.includes('Return `g3_criterion` as well, what the approved design has of G3, in its spec and in the test plan of `design.md`'),
      'the architect is told what to return for a design approved under the gates before G3');
  }],
  ['feature: resume_from verify measures the claim the run had; nothing before Verify runs again', async () => {
    const r = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    check(eqList(r.route, r.phases), `the route it logs is the resumed run's own: ${r.route}`);
    check(!r.keys.some((k) => ['director:spec', 'analyst:recon', 'architect:design', 'implementer:implement', 'test_engineer:unit'].includes(k)),
      `nothing before Verify: ${r.keys}`);
    check(r.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'resumed' && p.summary.includes('Verify again on c_WP2: WP1, WP2')),
      'the record says where it resumed, and with which packages');
    const setupIns = r.calls.find((c) => c.key === 'director:setup').ins;
    check(setupIns.resume_run_dir === RUN && setupIns.resume_from === 'verify', 'Setup reuses the run directory, told to check the resume before its smoke');
    const pe = r.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(pe && pe.ins.claim === '+20% output tok/s at equal HBM', `the claim the run had: ${pe && pe.ins.claim}`);
    check(r.result.done.map((d) => d.wp).join() === 'WP1,WP2', `the packages the run verified: ${JSON.stringify(r.result.done)}`);
    const rv = r.calls.find((c) => c.key === 'reviewer:review');
    check(rv && rv.ins.verified_work_packages.length === 2, 'the reviewer sees them');
    // G2 holds an accepted round's scores to the commit the task branch is at, which a run has from its
    // implementer. This run implemented nothing: it is at the commit the resume found the branch at, so the
    // round above was accepted on scores of that commit, and one that gives another commit's is not.
    const otherCommit = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'verify_engineer:verify': (ins, n, head) => ({ ...DEFAULTS['verify_engineer:verify'](ins, n, head), g2: { ...soundG2(ins, head), commit: 'c_WP1' } }) });
    check(otherCommit.result.status === 'blocked' && otherCommit.result.stopped_at === 'Verify'
      && JSON.stringify(otherCommit.result).includes('its scores are of c_WP1, and the commit under verification is c_WP2'),
      `a round whose scores are of another commit than the one the resume found is not accepted: ${otherCommit.result.status} at ${otherCommit.result.stopped_at}`);
    const told = readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8');
    check(phaseSection(told, 'resume').replace(/\s+/g, ' ').includes('Return the head in `head`, its full SHA, whatever `head_ok` says. InferPilot holds a '
      + 'Verify round\'s scores to the commit the branch is at. A resumed run implements nothing, so it has that commit from here alone, and a '
      + 'resume that names none stops')
      && phaseSection(told, 'setup').replace(/\s+/g, ' ').includes('It measures no baseline again either. Return the one the run measured, as for a '
        + 'baseline that is restored (step 4): `base_commit` as `run.json` has it, and `baseline_accuracy` from `RUN_DIR/baseline.json` and the '
        + 'results it names. InferPilot holds a Verify round\'s scores to them, as it did in the run'),
      'the director is told to name the commit the branch is at, and to return the baseline the run measured, which G2 holds a round to');
    const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(v && v.ins.spec_path === `${RUN}/feature_spec.md` && v.ins.design_path === `${RUN}/design.md` && rv && rv.ins.spec_path === v.ins.spec_path,
      `Verify and Review read the spec and the design the run had: ${v && JSON.stringify([v.ins.spec_path, v.ins.design_path])}`);
    // The claim is read as the run's Spec read it (G5 for a feature): no slowdown where the run claimed no gain or
    // measures with InferPilot's client, and a cost the user stated on either client.
    const claimOn = async (restored, args = {}) => ((await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, ...args }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), ...restored }),
      'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }),
    })).calls.find((c) => c.key === 'perf_engineer:perf_eval') || { ins: {} }).ins.claim;
    const NO_SLOWER = /^no gain is claimed: no slower than the baseline beyond the noise band, on the run's client$/;
    const BOUND = 'at most 5% below the baseline output tok/s (goal)';
    const ours = { client_script: 'template', workload: '{"isl":8000,"osl":1000,"conc":32}' };
    check(NO_SLOWER.test(await claimOn({ perf_required: false, perf_claim: '' })),
      'a run that claimed no gain is judged again on the same thing: that the feature is no slower than the baseline');
    check(NO_SLOWER.test(await claimOn({}, ours)), 'with InferPilot\'s client the source\'s gain is not the claim, as it was not in the run');
    check(await claimOn({ perf_claim: BOUND, perf_cost: true }, ours) === BOUND && await claimOn({ perf_claim: BOUND, perf_cost: true }) === BOUND,
      'a cost the user stated stays the claim, with InferPilot\'s client and with the task\'s own');
    check(NO_SLOWER.test(await claimOn({ perf_claim: BOUND }, ours)), 'a claim not marked as a cost is a gain, never claimed with InferPilot\'s client');
    // Spec's fallback client is InferPilot's wherever exp_root is now: it is in the run directory being resumed.
    for (const root of [path.dirname(RUN), '/another/root']) {
      const judged = (await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, exp_root: root,
        client_script: `${RUN}/scripts/fallback_client.sh` })).calls.find((c) => c.key === 'perf_engineer:perf_eval');
      check(judged && NO_SLOWER.test(judged.ins.claim), `the run's fallback client, exp_root now ${root}: the source's gain is not the claim (${judged && judged.ins.claim})`);
    }
    // So the answer always says which it is: one that leaves it out is no answer, and is asked for again.
    const unsaid = (ins) => Object.fromEntries(Object.entries({ ...DEFAULTS['director:resume'](ins), perf_claim: BOUND })
      .filter(([k]) => k !== 'perf_cost'));
    const resumeArgs = { mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, ...ours };
    const rendered = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }) };
    const silent = await run(resumeArgs, { ...rendered, 'director:resume': unsaid });
    check(silent.result.status === 'blocked' && silent.result.stopped_at === 'Setup' && !silent.keys.includes('verify_engineer:verify')
      && silent.result.phases.some((p) => p.phase === 'Setup' && p.summary.includes('the director restored nothing from the run directory')),
      `an answer that does not say whether the claim is a cost restores nothing: ${silent.result.status} at ${silent.result.stopped_at}`);
    const saidLater = await run(resumeArgs, { ...rendered,
      'director:resume': (ins, n) => (n === 1 ? unsaid(ins) : { ...unsaid(ins), perf_cost: true }),
    }, { schemaRetries: 1 });
    const costClaim = (saidLater.calls.find((c) => c.key === 'perf_engineer:perf_eval') || { ins: {} }).ins.claim;
    check(saidLater.keys.filter((k) => k === 'director:resume').length === 2 && costClaim === BOUND,
      `asked again, it says so, and the cost stays the claim: ${costClaim}`);
    const late = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, stop_after: 'Design' });
    check(late.result.status === 'ready_for_review', `a stop before Verify never holds in a run resumed there: ${late.result.status}`);
    const approved = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), design_auto_approved: true }),
    });
    const rep = approved.calls.find((c) => c.key === 'director:report');
    check(rep && rep.ins.phases.some((p) => p.phase === 'Design' && p.verdict === 'auto_approved'),
      'a design no human approved is still reported as such');
    // A feature's claim is a cost only where its spec says so. One that does not say is not read as no: on InferPilot's
    // client a cost taken for a gain is judged as no slowdown at all.
    const costOf = (cost, more = {}) => run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), perf_cost: cost, ...more }) });
    const unknown = await costOf(null);
    check(unknown.result.status === 'blocked' && unknown.result.stopped_at === 'Setup' && !unknown.keys.includes('verify_engineer:verify')
      && unknown.result.phases.some((p) => p.phase === 'Setup' && p.summary.includes('does not record whether the claim is a cost the user stated')),
      'a feature whose spec does not say whether its claim is a cost stops the resume');
    const noClaim = await costOf(null, { perf_required: false, perf_claim: '' });
    check(noClaim.result.status === 'ready_for_review'
      && NO_SLOWER.test((noClaim.calls.find((c) => c.key === 'perf_engineer:perf_eval') || { ins: {} }).ins.claim || ''),
      `one that states no claim has no cost to lose, and goes on: ${noClaim.result.status} at ${noClaim.result.stopped_at}`);
    const said = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8'), 'resume').replace(/\s+/g, ' ');
    check(said.includes('as the row under the claim in `RUN_DIR/feature_spec.md` says (*the claim is a cost the user stated*: `yes` or `no`)')
      && said.includes('`null` when the spec has no such row, or the row says neither: never `false` for it'),
      'whether a claim is a cost is the spec\'s own yes or no, and no answer where the spec gives none');
  }],
  ['feature: resume_from verify stops at Setup for a task that would measure otherwise, or state the run directory lost', async () => {
    const resumed = (extra, args = {}) => run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, ...args }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), ...extra(ins) }) });
    const stoppedFor = (r, what) => r.result.status === 'blocked' && r.result.stopped_at === 'Setup' && !r.keys.includes('verify_engineer:verify')
      && r.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.includes(what));
    const heldOut = await resumed((ins) => ({ task_definition: { ...ins.task_def, held_out: true } }));
    check(stoppedFor(heldOut, 'would measure otherwise than the one it resumes (held_out not as its run.json has them)'),
      `a held-out check the run had, dropped: ${JSON.stringify(heldOut.result.phases.at(-1))}`);
    // A round's scores are held to the commit the branch is at, and a resumed run has that commit from the resume
    // alone: one that confirms the branch and names no commit would stop at Verify with an accepted round.
    for (const [said, head] of [['an empty one', { head: '' }], ['none', { head: undefined }]]) {
      const noHead = await resumed(() => head);
      check(stoppedFor(noHead, 'the resume does not name the commit the task branch is at (head)'),
        `a resume that confirms the branch and names ${said} as its commit: ${JSON.stringify(noHead.result.phases.at(-1))}`);
    }
    // They are held to the baseline the run measured as well, which a resumed Setup returns and does not measure
    // again: one that returns none stops there, as in any run, before the resume restores anything.
    for (const [what, lacking] of [['its commit', { base_commit: '' }], ['its accuracy', { baseline_accuracy: [] }]]) {
      const noBaseline = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
        'director:setup': () => ({ ...DEFAULTS['director:setup'](), ...lacking }) });
      check(stoppedFor(noBaseline, 'Setup measured a baseline and did not return') && !noBaseline.keys.includes('director:resume'),
        `a resumed Setup that returns the run's baseline without ${what}: ${JSON.stringify(noBaseline.result.phases.at(-1))}`);
    }
    // G3, the workload stress test, is the task's to ask for (stress): a resume that leaves it out would be ready
    // with less measured than the run was to measure, and one that brings it where the run had none would start a
    // load of more than two days that the run never asked for.
    const had = (fields) => (ins) => ({ task_definition: { ...Object.fromEntries(Object.entries(ins.task_def).filter(([k]) => k !== 'stress')), ...fields } });
    const noG3 = await resumed(had({ stress: true }));
    check(stoppedFor(noG3, '(stress not as its run.json has them)'),
      `G3, which the run had, left out: ${JSON.stringify(noG3.result.phases.at(-1))}`);
    for (const [what, was] of [['had off', { stress: false }], ['did not name', {}]]) {
      const newG3 = await resumed(had(was), { stress: true });
      check(stoppedFor(newG3, '(stress not as its run.json has them)'),
        `G3, which the run ${what}, brought by the resume: ${JSON.stringify(newG3.result.phases.at(-1))}`);
    }
    // The word is read as the gate reads it (stressWord), in run.json too: written another way it is the same gate,
    // and a round of the resumed run owes G3's result as a round of the run did.
    const withG3 = (gates) => ({ 'verify_engineer:verify': (ins, n) => ({ ...DEFAULTS['verify_engineer:verify'](ins, n), gates }) });
    const resumedOnG3 = (answers) => run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, stress: 'TRUE' }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), ...had({ stress: ' True ' })(ins) }), ...answers });
    const sameGate = await resumedOnG3(withG3({ G0: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q)', G3: G3_PASS }));
    const gated = sameGate.calls.find((c) => c.key === 'verify_engineer:verify');
    check(sameGate.result.status === 'ready_for_review' && gated && gated.ins.stress === true,
      `the same gate goes on, and Verify is given it: ${sameGate.result.status} at ${sameGate.result.stopped_at}`);
    const unrun = await resumedOnG3(withG3({ G0: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q)', G3: 'not run: not asked' }));
    check(unrun.result.status === 'blocked' && unrun.result.stopped_at === 'Verify'
      && unrun.result.phases.some((p) => p.phase === 'Verify' && p.summary.startsWith('stress is on, and the round was accepted without G3\'s result')),
      `and a round of the resumed run is not accepted without G3's result: ${unrun.result.status} at ${unrun.result.stopped_at}`);
    const workload = { input_len: 8192, output_len: 1024, concurrency: 64 };
    const sameRun = await resumed((ins) => ({ task_definition: { ...ins.task_def, workload: { concurrency: 64, output_len: 1024, input_len: 8192 },
      tune: 'false', apply_prs: '#46329' } }), { workload, client_script: '/s/client.sh', apply_prs: ['#46329'] });
    check(sameRun.result.status === 'ready_for_review', `the same settings written another way are the same task: ${sameRun.result.status}`);
    check(stoppedFor(await resumed(() => ({ task_definition: null })), 'records no task definition'), 'no run.json: nothing to hold the task against');
    for (const k of ['known_issues', 'handoffs']) {
      check(stoppedFor(await resumed(() => ({ [k]: null })), `no readable ${k}.json`), `${k}.json lost: the resume stops`);
    }
    check(stoppedFor(await resumed(() => ({ perf_claim: '' })), 'a claim its run directory does not record'), 'a claim the run had, lost');
    const doc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8'), 'resume').replace(/\s+/g, ' ');
    check(doc.includes('the commit the run\'s last Verify round ran on') && doc.includes('may be a revert InferPilot made after Implement'),
      'the head a resume holds the branch to is where the last Verify round began, a kernel revert included');
    check(doc.includes('and the gate the task asked for, G3, the workload stress test: `stress`'),
      'the director, who checks the task before its smoke, is told that the gate is held against run.json too');
    const verifyDoc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'verify_engineer.md'), 'utf8'), 'verify').replace(/\s+/g, ' ');
    const firstRow = '0. Before anything starts, write the round\'s first Run log row in `RUN_DIR/experiment_ledger.md`: the round and the commit it '
      + 'runs on (`git -C <worktree> rev-parse HEAD`, the worktree clean).';
    check(verifyDoc.includes(firstRow)
      && doc.includes('each round\'s first row in the ledger\'s Run log'), 'each Verify round records the commit it starts on, where a resume reads it');
    // The round is told so before the step that launches its servers: told in the step that records the round's
    // results, a round cut off before that step would have left no row for the resume to read.
    check(verifyDoc.includes(firstRow) && verifyDoc.indexOf(firstRow) < verifyDoc.indexOf('1. Launch the feature build and the baseline')
      && verifyDoc.includes('The row is there also where this call ends without a result')
      && !verifyDoc.slice(verifyDoc.indexOf('1. Launch the feature build and the baseline')).includes('written before anything starts'),
      'the round is told to write that row before the step that launches anything, not in the step that records its results');
    // Verify again on the same commit would give G3 the directory of the round that had no result: the script
    // adds to the files it finds, and what that round wrote there would be judged with this one's passes.
    check(verifyDoc.includes('Each attempt has a directory of its own: where an earlier attempt wrote to `RUN_DIR/logs/g3_<arm>` (a G3 run again on '
      + 'the fix, or one that a call without a result left unfinished), leave it as it is and give this one `RUN_DIR/logs/g3_<arm>_<n>`, the '
      + 'first `<n>` from 2 not taken')
      && verifyDoc.includes('so two attempts in one directory would be judged as one run, across two servers; it starts in no directory an attempt '
        + 'wrote to (exit 2)'),
      'a G3 run again on a commit writes in no directory an earlier run of it wrote to');
    const report = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8'), 'report').replace(/\s+/g, ' ');
    check(report.includes('it writes `RUN_DIR/run_report_<n>.md` instead') && report.includes('`run_report.md` stays the report of the run it resumed'),
      'a resume that stopped at Setup leaves the report it resumed from as it was');
  }],
  ['feature: resume_from verify restores the known issues and kernel hand-offs the run had', async () => {
    const ki = { id: 'KI-009', title: 'G3 collapse on the baseline too' };
    const h = { id: 'K-WP1', wp: 'WP1', owner: 'kernel_workflow', status: 'integrated', integrated_wp: 'K-K-WP1', commit: 'c_K', retries: 0 };
    const r = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), known_issues: [ki], handoffs: [h] }),
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, failures: [{ gate: 'G3', failure_class: 'collapse' }] } : { all_pass: true, failures: [] }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'bs=1', summary: 'the kernel' }),
    });
    const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(v && (v.ins.known_issues || []).some((k) => k.id === 'KI-009'), 'Verify knows the baseline failures the run proved');
    const rv = r.calls.find((c) => c.key === 'implementer:rollback' && c.ins.revert);
    check(rv && rv.ins.revert === 'c_K', `a kernel regression reverts the commit the run integrated: ${rv && JSON.stringify(rv.ins)}`);
    // A hand-off is restored as the file has it or not at all: one without its id would be left out of the
    // result and of the next report, and an integrated one without its commit would be reset, not reverted.
    const resumedWith = (handoffs) => run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), known_issues: [ki], handoffs }) });
    const stoppedFor = (x, what) => x.result.status === 'blocked' && x.result.stopped_at === 'Setup' && !x.keys.includes('verify_engineer:verify')
      && x.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.includes(what));
    const recorded = { id: 'O2', owner: 'hyperloom', source: 'plan', status: 'recorded' };
    const without = (key) => Object.fromEntries(Object.entries(h).filter(([k]) => k !== key));
    for (const [what, entry] of [['its id', without('id')], ['an id that says anything', { ...h, id: ' ' }],
      ['the commit that integrated it', without('commit')], ['that commit, left empty', { ...h, commit: '' }],
      ['the package that integrated it', { ...h, integrated_wp: null }]]) {
      const partial = await resumedWith([recorded, entry]);
      check(stoppedFor(partial, 'handoffs.json holds a hand-off without its id, or an integrated one without the package or the commit that integrated it'),
        `a hand-off recorded without ${what} is neither left out nor rolled back another way: ${partial.result.status} at ${partial.result.stopped_at}`);
    }
    const pending = { id: 'K-WP2', wp: 'WP2', owner: 'kernel_workflow', source: 'implement', status: 'not_integrated' };
    const kept = await resumedWith([h, pending, recorded]);
    const back = kept.result.handoffs.map((x) => `${x.id}:${x.status}`);
    check(kept.result.status === 'ready_for_review' && eqList(back, ['K-WP1:integrated', 'K-WP2:not_integrated', 'O2:recorded'])
      && kept.result.known_issues.length === 1, `whole hand-offs come back as they were, one that needs no commit among them: ${back}`);
    const said = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8'), 'resume').replace(/\s+/g, ' ');
    check(said.includes('Give every entry as the file has it, never leaving one out and never completing one: a hand-off without its `id`, or an '
      + 'integrated one without the package and the commit that integrated it (`integrated_wp`, `commit`), stops the resume'),
      'the director returns a hand-off as its file has it');
  }],
  ['feature: resume_from verify is for a run whose Verify ended without a result, which its report wrote down; no other run is resumed there', async () => {
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const stateOf = (r) => (r.calls.find((c) => c.key === 'director:report') || { ins: {} }).ins.run_state;
    const stoppedFor = (r, what) => r.result.status === 'blocked' && r.result.stopped_at === 'Setup' && !r.keys.includes('verify_engineer:verify')
      && r.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.includes(what));
    // The report is given that Verify ended without a result where it did, and nowhere else: a round that failed
    // had its result, and so had a run that stopped after Verify or passed it; one that stopped before Verify
    // never got there.
    const noResult = await run({ mode: 'feature', task: 't' }, { 'verify_engineer:verify': () => null });
    const unfinished = { verify_unfinished: true, timed_out_calls: [], run_tagged: true };
    check(ended(noResult) === 'blocked at Verify' && eqList(stateOf(noResult), unfinished),
      `the report of a run whose Verify ended without a result is given that to write down: ${ended(noResult)}, ${JSON.stringify(stateOf(noResult))}`);
    const failedRound = await run({ mode: 'feature', task: 't', max_investigate_rounds: 0 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2', failure_class: 'accuracy' }] }) });
    const afterImplement = await run({ mode: 'feature', task: 't', stop_after: 'Implement' });
    for (const [how, r, at] of [['a round failed, with its result', failedRound, 'blocked at Verify'],
      ['the run stopped after Verify', await run({ mode: 'feature', task: 't', stop_after: 'Verify' }), 'stopped at Verify'],
      ['Verify passed', await run({ mode: 'feature', task: 't' }), 'ready_for_review at PR'],
      ['the run stopped after Implement, before Verify', afterImplement, 'stopped at Implement']]) {
      check(ended(r) === at && eqList(stateOf(r), {}), `where ${how}, the report is given no such word: ${ended(r)}, ${JSON.stringify(stateOf(r))}`);
    }
    // A run directory holds what its last report was given. A feature that stopped after Implement left every
    // record Verify reads, and has its Kernel phase still ahead: resumed from Verify, it would skip that phase.
    const resumedOn = (state, more = {}) => run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), run_state: state }), ...more });
    const unsaid = 'run_state.json does not say that the run\'s Verify ended without a result (verify_unfinished)';
    const early = await resumedOn(stateOf(afterImplement));
    check(stoppedFor(early, unsaid) && early.result.phases.some((p) => p.summary.includes('a run whose Verify had a result, or that never reached '
      + 'Verify, is not resumed there, and the task is run again from its start')),
      `a run that stopped after Implement is not resumed from Verify, and is told how the task goes on: ${ended(early)}, ${JSON.stringify(early.result.phases.at(-1))}`);
    check(stoppedFor(await resumedOn(stateOf(failedRound)), unsaid), 'nor is one whose Verify failed with a result');
    for (const word of [false, 'true', 1, null]) {
      check(stoppedFor(await resumedOn({ verify_unfinished: word }), unsaid), `only true says so: ${JSON.stringify(word)} does not`);
    }
    check(stoppedFor(await resumedOn(null), 'the run directory has no readable run_state.json'), 'a file that is missing or does not parse stops the resume');
    // The run whose Verify had no result is resumed. Its own Verify has one: its report is given nothing of the
    // kind, whatever the run restored, and a second resume in that run directory is turned down.
    const goesOn = await resumedOn(stateOf(noResult));
    check(ended(goesOn) === 'ready_for_review at PR' && eqList(stateOf(goesOn), {}),
      `a resumed run that finishes writes no such word: ${ended(goesOn)}, ${JSON.stringify(stateOf(goesOn))}`);
    check(stoppedFor(await resumedOn(stateOf(goesOn)), unsaid), 'so it is not resumed from Verify a second time');
    const again = await resumedOn(stateOf(noResult), { 'verify_engineer:verify': () => null });
    const ar = again.result.next.rerun_with || {};
    check(ended(again) === 'blocked at Verify' && eqList(stateOf(again), unfinished) && ar.resume_from === 'verify' && ar.run_dir === RUN,
      `a resumed run whose Verify has no result either says so in its turn, and its result offers the resume again: ${ended(again)}, ${JSON.stringify(ar)}`);
    // A resumed run that stops at Verify or after it had its Verify: run again without the stop only, it would be
    // resumed in that run directory once more, and turned down. Its rerun is the task from its start, with no run
    // to resume, as a field or as an answer an earlier run was given. Merged as the runner merges it
    // (runtime/run.mjs), it starts the task over.
    const asRunner = (args, rr) => ({ ...args, ...rr, ...(rr.answers ? { answers: { ...(args.answers || {}), ...rr.answers } } : {}) });
    const named = { mode: 'feature', task: 't', stop_after: 'Verify', answers: { resume_from: 'verify', run_dir: RUN } };
    const halted = await run(named);
    const hr = halted.result.next.rerun_with || {};
    check(ended(halted) === 'stopped at Verify' && halted.keys.includes('director:resume') && eqList(stateOf(halted), {})
      && hr.stop_after === '' && hr.resume_from === '' && hr.run_dir === '' && hr.request === '' && hr.mode === 'feature' && hr.task === 't'
      && eqList(hr.answers, { resume_from: null, run_dir: null })
      && halted.result.next.say.includes('run again without stop_after and without resume_from: the task starts over.'),
      `a resumed run that stops after Verify offers the task from its start, not the resume without the stop: ${ended(halted)}, ${
        JSON.stringify(halted.result.next)}`);
    const onward = await run(asRunner(named, hr));
    check(!onward.keys.includes('director:resume') && onward.phases[1] === 'Spec' && ended(onward) === 'ready_for_review at PR'
      && !('stop_after' in onward.result.task_def), `which then runs from its start to its end: ${ended(onward)}, ${onward.phases}`);
    for (const stop of ['Performance', 'Review']) {
      const later = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, stop_after: stop });
      const lr = later.result.next.rerun_with || {};
      check(ended(later) === `stopped at ${stop}` && lr.stop_after === '' && lr.resume_from === '' && lr.run_dir === '' && lr.task === 't' && !lr.answers,
        `so does one that stops after ${stop}: ${ended(later)}, ${JSON.stringify(lr)}`);
    }
    let verified = false;
    const byFile = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN },
      { 'verify_engineer:verify': () => { verified = true; return DEFAULTS['verify_engineer:verify'](); } },
      { control: () => (verified ? { stop_after: 'now' } : {}) });
    const fr = byFile.result.next.rerun_with || {};
    check(ended(byFile) === 'stopped at Verify' && fr.stop_after === '' && fr.resume_from === '' && fr.run_dir === ''
      && byFile.result.next.say.startsWith('Stopped after Verify, as the control file asked. To go on, run again without stop_after and without resume_from'),
      `and one the control file stops there: ${ended(byFile)}, ${JSON.stringify(byFile.result.next)}`);
    // The task that is run again is the one the run was about, whole. A resume may be given another task and goal
    // than its run's, and names the run to resume wherever the caller named it: the rerun has the run's own task
    // and goal and nothing to resume, as a field, as an answer an earlier run was given, or in the request's words.
    const given = (r, key) => (r.calls.find((c) => c.key === key) || { ins: {} }).ins;
    const theRuns = { task: 'sglang#1', goal: 'the port passes its gates' };
    const haltedAs = (args, was) => run(args, { 'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins),
      task_definition: Object.fromEntries(Object.entries({ ...ins.task_def, ...was }).filter(([, v]) => v !== '')) }) });
    const worded = { mode: 'feature', request: `go on from Verify with the run in ${RUN}`, task: 'sglang#2', goal: 'another goal', stop_after: 'Verify',
      answers: { resume_from: 'verify', run_dir: RUN } };
    const sent = await haltedAs(worded, theRuns);
    const sr = sent.result.next.rerun_with || {};
    check(ended(sent) === 'stopped at Verify' && sr.mode === 'feature' && sr.task === theRuns.task && sr.goal === theRuns.goal && sr.stop_after === ''
      && sr.resume_from === '' && sr.run_dir === '' && sr.request === '' && eqList(sr.answers, { resume_from: null, run_dir: null }),
      `the rerun is the run's own task, with no run to resume in a field, an answer or the request: ${ended(sent)}, ${JSON.stringify(sr)}`);
    const fresh = await run(asRunner(worded, sr));
    const begun = given(fresh, 'director:setup');
    check(!fresh.keys.includes('intake:define') && !fresh.keys.includes('director:resume') && fresh.phases[1] === 'Spec'
      && begun.task === theRuns.task && begun.goal === theRuns.goal && !begun.resume_from
      && !('resume_from' in fresh.result.task_def) && !('run_dir' in fresh.result.task_def),
      `run with it, the task the run was about starts over, and the other task is not started in its place: ${ended(fresh)}, ${fresh.phases}, ${
        JSON.stringify(fresh.result.task_def)}`);
    // A goal the run did not have is not the task's either, where an answer gave it too; answers given as a JSON
    // string are carried whole, so that the others are not lost with the ones that are cleared.
    const asText = { mode: 'feature', task: 'sglang#1', stop_after: 'Verify',
      answers: JSON.stringify({ resume_from: 'verify', run_dir: RUN, goal: 'another goal', platform: 'MI355X' }) };
    const ungoaled = await haltedAs(asText, { goal: '' });
    const ur = ungoaled.result.next.rerun_with || {};
    check(ended(ungoaled) === 'stopped at Verify' && ur.goal === '' && ur.platform === 'MI355X'
      && eqList(ur.answers, { resume_from: null, run_dir: null, goal: null, platform: 'MI355X' }),
      `a goal the run did not have is cleared where the answer gave it, and the other answers stay: ${ended(ungoaled)}, ${JSON.stringify(ur)}`);
    const goalless = await run(asRunner(asText, ur));
    check(!goalless.keys.includes('director:resume') && goalless.phases[1] === 'Spec' && !('goal' in goalless.result.task_def)
      && goalless.result.task_def.platform === 'MI355X', `and the run that starts over has none: ${JSON.stringify(goalless.result.task_def)}`);
    // A run of the task that stops there has nothing to resume, and its rerun lifts the stop alone.
    const plain = await run({ mode: 'feature', task: 't', stop_after: 'Verify' });
    check(ended(plain) === 'stopped at Verify' && eqList(plain.result.next.rerun_with, { stop_after: '' })
      && plain.result.next.say.includes('run again without stop_after: the task starts over.'),
      `a run of the task that stops after Verify is run again without the stop only: ${JSON.stringify(plain.result.next.rerun_with)}`);
    // One that stops at Setup wrote no state of its own: its run directory still says what the run it resumes
    // left, and its rerun lifts the stop alone.
    const held = { mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, stop_after: 'Setup' };
    const atSetup = await run(held);
    check(ended(atSetup) === 'stopped at Setup' && !atSetup.keys.includes('director:resume') && eqList(atSetup.result.next.rerun_with, { stop_after: '' }),
      `a resumed run that stops after Setup is run again without the stop only: ${ended(atSetup)}, ${JSON.stringify(atSetup.result.next.rerun_with)}`);
    const resumedAgain = await run(asRunner(held, atSetup.result.next.rerun_with));
    check(ended(resumedAgain) === 'ready_for_review at PR' && resumedAgain.keys.includes('director:resume') && resumedAgain.phases[1] === 'Verify',
      `and the run started from it is resumed from Verify: ${ended(resumedAgain)}, ${resumedAgain.phases}`);
    // The director is told what the workflow holds a resume to, where each of its phases reads or writes the word.
    const read = (...at) => readFileSync(path.join(INFERPILOT, ...at), 'utf8');
    const said = (phase) => phaseSection(read('roles', 'director.md'), phase).replace(/\s+/g, ' ');
    check(said('setup').includes('the run\'s Verify ended without a result, as its `run_state.json` says (`verify_unfinished`')
      && said('setup').includes('a run whose Verify had a result, or that never reached Verify, is not resumed)'),
      'Setup looks, before its smoke, for the word that the run\'s Verify ended without a result');
    check(said('resume').includes('A Run log without such a row is left by a round that ended before it wrote one, which it does before anything '
      + 'starts (`verify_engineer.md`, step 0), or by a run that never reached Verify.')
      && said('resume').includes('Only the first is resumed, on the last commit Implement verified, and `run_state` says which of the two it is (`verify_unfinished`'),
      'the last commit Implement verified stands for a round that wrote no first row, and for no run that never reached Verify');
    check(said('resume').includes('It says that the run\'s Verify ended without a result (`verify_unfinished: true`), which the report of such a run was '
      + 'given, and of no other: a file that does not say so stops the resume.')
      && said('resume').includes('one that never reached Verify has phases ahead of it that a resume would skip (Kernel, for a `feature` stopped after Implement)')
      && said('resume').includes('"run_state": {"verify_unfinished": true'), 'the director gives the word back as the file has it, and is told what it decides');
    check(said('report').includes('Each replaces the file an earlier run left there and takes nothing from it: `run_state` says that Verify ended without a '
      + 'result (`verify_unfinished`) only where you are given that, and on that word a run is resumed from Verify.'),
      'the report writes the word only where it is given it, over what an earlier run left');
    // The director is told what to write down and what to give back, and that it is put together from no other record.
    check(said('report').includes('Write `handoffs`, `known_issues` and `run_state` as given to `RUN_DIR/handoffs.json`, `RUN_DIR/known_issues.json` and '
      + '`RUN_DIR/run_state.json`, which a run resumed from Verify restores: each whole and unchanged, and one you were not given as empty')
      && said('report').includes('A run that stopped at Setup writes none of them'), 'the report writes the run\'s state down as it is given');
    check(said('resume').includes('`run_state`, as the report wrote it to `RUN_DIR/run_state.json`, in the same way')
      && said('resume').includes('`null` for a file that is missing or does not parse')
      && said('resume').includes('Take none of it from another record, and add nothing to it: a key the file does not have is left out, never given as `null`'),
      'and the resume gives it back as the file holds it');
    check(read('README.md').includes('| `handoffs.json`, `known_issues.json`, `run_state.json` |')
      && read('README.zh-CN.md').includes('| `handoffs.json`、`known_issues.json`、`run_state.json` |'), 'both READMEs list the file among what a run directory holds');
    check(read('README.md').includes('says whether the run\'s Verify ended without a result: only such a run is resumed from Verify. It names')
      && read('README.zh-CN.md').includes('记录这次运行的 Verify 是否没有结果就结束：只有这样的运行才能从 Verify 续跑。它还记录'),
      'both READMEs say what `run_state.json` decides for a resume');
  }],
  ['feature: a run with a call that timed out and no runner\'s tag on its processes is not resumed from Verify, and its result does not offer it', async () => {
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const given = (r, key) => (r.calls.find((c) => c.key === key) || { ins: {} }).ins;
    const stateOf = (r) => given(r, 'director:report').run_state;
    const stoppedFor = (r, what) => r.result.status === 'blocked' && r.result.stopped_at === 'Setup' && !r.keys.includes('verify_engineer:verify')
      && r.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.includes(what));
    const late = (answer) => async (ins) => {
      await new Promise((resolve) => setTimeout(resolve, 400));
      return answer(ins);
    };
    const quick = { mode: 'feature', task: 't', agent_timeout_ms: 100 };
    const slowVerify = { 'verify_engineer:verify': late(() => ({ all_pass: true, failures: [] })) };
    // A call that timed out is not cancelled: its agent may still be at work when the run is resumed. Under
    // InferPilot's runner every process of a run carries the runner's tag, by which the resumed Setup looks for
    // that agent: the report of such a run is given the calls that timed out and the tag, and its result offers
    // the resume.
    const tagged = await run(quick, slowVerify);
    check(ended(tagged) === 'blocked at Verify'
      && eqList(stateOf(tagged), { verify_unfinished: true, timed_out_calls: ['verify_engineer#0'], run_tagged: true })
      && (tagged.result.next.rerun_with || {}).resume_from === 'verify',
      `under the runner, a Verify that timed out is written down as that, and is offered again: ${ended(tagged)}, ${JSON.stringify(stateOf(tagged))}`);
    // Claude Code's Workflow tool has no runner, and a run started through it tags nothing: nothing would show a
    // later run whether that agent has ended. Its report writes down that too, and its result offers no run from
    // Verify, nor the task from its start in its place: the agent would meet that one just the same.
    const untagged = await run(quick, slowVerify, { workflowTool: true });
    const un = untagged.result.next;
    check(ended(untagged) === 'blocked at Verify'
      && eqList(stateOf(untagged), { verify_unfinished: true, timed_out_calls: ['verify_engineer#0'], run_tagged: false }),
      `through the Workflow tool, the report is given that the run tagged nothing: ${ended(untagged)}, ${JSON.stringify(stateOf(untagged))}`);
    check(un.rerun_with === undefined
      && un.say.startsWith('Verify ended without a result: the verify engineer returned nothing. Nothing was measured against the change, and the run '
        + 'is not offered again from Verify: verify_engineer#0 timed out, which cancels no agent, and this run was not started by InferPilot\'s runner, '
        + 'which alone tags the processes of a run, so a later run could not tell whether that agent has ended.')
      && un.say.includes('End the session that ran it, check that nothing of it still runs, then run the task again from its start.')
      && (un.user || []).some((u) => u.includes('timed out after') && u.includes('may still be running')),
      `and its result says why no run from Verify is offered, and what is: ${JSON.stringify(un)}`);
    // A call that returned nothing has ended, whoever started the run: it left no agent at work, and the run is offered again.
    const silent = await run({ mode: 'feature', task: 't' }, { 'verify_engineer:verify': () => null }, { workflowTool: true });
    check(ended(silent) === 'blocked at Verify' && eqList(stateOf(silent), { verify_unfinished: true, timed_out_calls: [], run_tagged: false })
      && (silent.result.next.rerun_with || {}).resume_from === 'verify',
      `a Verify that returned nothing is offered again through the Workflow tool as well: ${ended(silent)}, ${JSON.stringify(stateOf(silent))}`);
    // Any call of the run that timed out counts, not Verify's alone: the check of the GPUs before the round is an
    // agent too, and stops what it finds running.
    const slowCheck = await run(quick, { 'verify_engineer:gpus': late(DEFAULTS['verify_engineer:gpus']), 'verify_engineer:verify': () => null },
      { workflowTool: true });
    check(ended(slowCheck) === 'blocked at Verify' && eqList(stateOf(slowCheck).timed_out_calls, ['verify_engineer:gpus#0'])
      && slowCheck.result.next.rerun_with === undefined && slowCheck.result.next.say.includes('from Verify: verify_engineer:gpus#0 timed out'),
      `another call of the run that timed out withholds the offer just the same: ${ended(slowCheck)}, ${JSON.stringify(stateOf(slowCheck))}`);
    // The resumed run is held to what the file says, as that report wrote it down, whoever starts the resume: it is
    // the earlier run's processes that carry no tag.
    const resumedOn = (state, opts) => run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), run_state: state }) }, opts);
    const hidden = 'and the run\'s processes carry no runner\'s tag (run_tagged): a call that timed out is not cancelled, and without the tag nothing '
      + 'shows whether its agent has ended, so the run is not resumed from Verify: once the session that ran it has ended, the task is run again from its start';
    for (const [who, opts] of [['the runner', undefined], ['the Workflow tool', { workflowTool: true }]]) {
      const refused = await resumedOn(stateOf(untagged), opts);
      check(stoppedFor(refused, `run_state.json says that verify_engineer#0 timed out, ${hidden}`),
        `started by ${who}, the resume of that run stops at Setup: ${ended(refused)}, ${JSON.stringify(refused.result.phases.at(-1))}`);
      check(ended(await resumedOn(stateOf(silent), opts)) === 'ready_for_review at PR',
        `started by ${who}, an untagged run none of whose calls timed out is resumed`);
    }
    check(ended(await resumedOn(stateOf(tagged))) === 'ready_for_review at PR',
      'a run under the runner is resumed after a call that timed out: Setup can look for its agent');
    // Only what the file says counts. One that does not say which calls timed out is not taken for a run without
    // any, a call it cannot name is a call all the same, and only true is a tag.
    for (const [what, state, why] of [
      ['a file that says neither', { verify_unfinished: true }, 'run_state.json does not say which calls of the run timed out (timed_out_calls), and the run\'s processes'],
      ['calls given in a word', { verify_unfinished: true, timed_out_calls: 'none', run_tagged: false }, 'run_state.json does not say which calls of the run timed out'],
      ['a call it cannot name', { verify_unfinished: true, timed_out_calls: [null], run_tagged: false }, 'run_state.json says that a call of the run timed out, and the run\'s processes'],
      ['a tag given in a word', { verify_unfinished: true, timed_out_calls: ['verify_engineer#0'], run_tagged: 'true' }, 'run_state.json says that verify_engineer#0 timed out'],
    ]) {
      const r = await resumedOn(state);
      check(stoppedFor(r, why), `${what} stops the resume: ${ended(r)}, ${JSON.stringify(r.result.phases.at(-1))}`);
    }
    for (const [what, state] of [['the tag, whatever the calls', { verify_unfinished: true, run_tagged: true }],
      ['no call that timed out, without a word on the tag', { verify_unfinished: true, timed_out_calls: [] }]]) {
      const r = await resumedOn(state);
      check(ended(r) === 'ready_for_review at PR', `a file that says ${what} is enough: ${ended(r)}`);
    }
    // A run that never ended without a result at Verify is given none of this to write down, timed out or not.
    const atImplement = await run(quick, { 'implementer:implement': late((ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}` })) },
      { workflowTool: true });
    check(ended(atImplement) === 'blocked at Implement' && eqList(stateOf(atImplement), {}),
      `a run stopped elsewhere by a call that timed out writes no state of Verify's: ${ended(atImplement)}, ${JSON.stringify(stateOf(atImplement))}`);
    // The report of a run with a call that timed out is told which, wherever the run stopped: that call's agent may
    // be using the baseline worktree, which the report then leaves. One of a run without any is told nothing.
    const toldOf = (r) => given(r, 'director:report').timed_out_calls;
    check(eqList(toldOf(tagged), ['verify_engineer#0']) && eqList(toldOf(untagged), ['verify_engineer#0'])
      && eqList(toldOf(atImplement), ['implementer:WP1#0'])
      && toldOf(silent) === undefined && toldOf(await run({ mode: 'feature', task: 't' })) === undefined,
      `the report is given the calls that timed out, and none where none did: ${JSON.stringify([toldOf(tagged), toldOf(atImplement), toldOf(silent)])}`);
    // A round or a gate that returned without a result has ended, and may have left what it launched: a server on
    // the baseline worktree, a suite. The report is told of those as well, whoever started the run, and of none
    // where every call said that what it started has stopped.
    const leftOf = (r) => given(r, 'director:report').left_running;
    const noGate = await run({ mode: 'feature', task: 't' }, { 'test_engineer:unit': () => null }, { workflowTool: true });
    const stuck = await run({ mode: 'feature', task: 't' }, { 'verify_engineer:verify': () => ({ all_pass: false,
      failures: [{ gate: 'G1', blocking: true, summary: 'x' }], left_running: 'server pid 4242 on GPU 0' }) });
    check(eqList(leftOf(silent), ['Verify round 0 may have left its servers running']) && toldOf(silent) === undefined
      && eqList(leftOf(tagged), ['Verify round 0 may have left its servers running'])
      && ended(noGate) === 'blocked at Implement' && eqList(leftOf(noGate), ['the unit gate of WP1 may have left runs going'])
      && eqList(leftOf(stuck), ['Verify round 0 left running: server pid 4242 on GPU 0'])
      && leftOf(atImplement) === undefined && leftOf(await run({ mode: 'feature', task: 't' })) === undefined,
      `the report is given the rounds and gates that may have left something running, and none where none did: ${
        JSON.stringify([leftOf(silent), leftOf(tagged), leftOf(noGate), leftOf(stuck), leftOf(atImplement)])}`);
    const read = (...at) => readFileSync(path.join(INFERPILOT, ...at), 'utf8');
    const said = (phase) => phaseSection(read('roles', 'director.md'), phase).replace(/\s+/g, ' ');
    check(said('report').includes('`timed_out_calls` (the calls of this run that timed out, where any did), `left_running` (the gates and rounds of this '
      + 'run that returned without a result, or could not stop what they started, and may have left servers or suites running, where any did)')
      && said('report').includes('So does a run with `timed_out_calls` or `left_running`, wherever it stopped: a call that timed out is not cancelled, and '
        + 'its agent, or a server it started, may be using the worktree now; a gate or a round that returned without a result may have left a baseline '
        + 'server running on it.')
      && said('report').includes('Say in the report that `RUN_DIR/base` is left, for which call, gate or round, and that the command above removes it once '
        + 'that call\'s agent and what it started have stopped'),
      'the report leaves the baseline worktree where a call of the run timed out or may have left something running, and says how it is removed later');
    check(said('report').includes('The calls that timed out and whether the run\'s processes are tagged go with that word as given (`timed_out_calls`, '
      + '`run_tagged`): the resume is held to them as well.'), 'and writes the calls and the tag down with the word that Verify ended without a result');
    // Setup looks for the earlier run's agent by the runner's tag, and is told what that look cannot show.
    check(said('setup').includes('The list holds only what a runner tagged. A run started through Claude Code\'s Workflow tool had no runner, and neither '
      + 'its agents nor what they started carry a tag: of such a run the list shows nothing, ended or not.')
      && said('setup').includes('Its `run_state.json` says which it was (`run_tagged`) and which of its calls timed out (`timed_out_calls`; step 5 there).')
      && said('setup').includes('Where a call timed out in a run that was not tagged, or the file of such a run does not say which calls timed out, this '
        + 'check fails whatever the list shows: nothing tells whether that call\'s agent is still at work, and the run is not resumed from Verify')
      && said('setup').includes('A run none of whose calls timed out left no agent at work, tagged or not.'),
      'Setup fails that check, before its smoke, for a run whose timed-out call it could not see');
    // What the run left is looked for before anything is restored, checked out or started, and whatever either
    // list shows stops the resume: the file names no tag to tell the earlier run's processes from another's.
    check(said('setup').includes('first check, reading only, everything the resume needs (PHASE=resume, steps 1 to 5), and before all else what the run '
      + 'left (its `run_state.json`, and the two lists below of what still runs): until those three pass, restore no branch, check none out and start '
      + 'nothing, since a call of that run may be at work in the checkout.'),
      'Setup looks for what the run left before it restores or checks out the branch, or starts anything');
    // The branch is read after those three, still changing nothing. One that is only in the run's bundle is read
    // there: a check of the worktree's HEAD that had to pass before any checkout would never let it be restored.
    check(said('setup').includes('The branch is then read where it is, still changing nothing: in `framework_dir`, or, where it is only in the run\'s '
      + 'bundle (a replaced container), in the bundle, whose head `git bundle list-heads RUN_DIR/branch.bundle` gives. Restore it (step 2) and check it '
      + 'out only once every check has passed, and confirm before the smoke that the worktree\'s HEAD is the commit the checks were made of.'),
      'a branch that is only in the run\'s bundle is checked there, and restored and checked out once every check has passed');
    check(said('setup').includes('Any process it lists fails this check: `run_state.json` does not name the earlier run\'s tag, and need not, since one '
      + 'task runs on a machine at a time. What another runner tagged is an agent, a server or a suite of a run that has not ended, the earlier run\'s or '
      + 'not, and nothing is measured next to it.')
      && !said('setup').includes('one that is the earlier run\'s agent, or a server or suite of its, has not ended'),
      'whatever another runner tagged fails the check: Setup is not left to tell whose it is');
    // A call that returned nothing left no agent, and may have left what it launched. A launch is known by its
    // log, which lies in the run directory, tagged or not: Setup lists what still runs of those, read only.
    check(said('setup').includes('What its calls launched is another matter: a Verify round that returned nothing, or could not stop what it started, may '
      + 'have left a server or a suite running, and one that holds no GPU memory yet does not show in step 0.')
      && said('setup').includes('Every launch gives its processes the path of its log (`INFERPILOT_LAUNCH`; `env_hygiene.md`, *Servers*), whoever started '
        + 'the run, runner or not: `for f in $(grep -l -s -z \'^INFERPILOT_LAUNCH=\' /proc/[0-9]*/environ); do')
      && said('setup').includes('lists the processes of the launches that still run, each with its log. Run it where the run\'s launches ran: in the '
        + '`container` when that is set, here otherwise. Any process it lists fails this check as well, in a run that was tagged and in one that was not: '
        + 'this run has launched nothing yet, so a launch that still runs was left by an earlier one, whose log lies in this run directory or, for a '
        + 'container that does not see it, in that container\'s `/tmp`.')
      && !said('setup').includes('a server it left running shows on its GPUs, which step 0 found idle'),
      'Setup lists what the run\'s launches left running, and stops for any of it');
    check(said('resume').includes('With that word the file says which calls of the run timed out (`timed_out_calls`, `[]` for none) and whether the run\'s '
      + 'processes carry a runner\'s tag (`run_tagged`).')
      && said('resume').includes('a run with such a call and no tag is not resumed, nor is an untagged one whose file does not say which calls timed out')
      && said('resume').includes('"run_state": {"verify_unfinished": true, "timed_out_calls": [], "run_tagged": true}')
      && said('resume').includes('and why a run that tagged none of its processes is not resumed after a call that timed out (step 5)'),
      'the resume gives the calls and the tag back as the file has them, and is told what they decide');
    check(said('resume').includes('A call that returned nothing may have left the servers and suites it launched; one that timed out was not cancelled, and '
      + 'its agent may be at work still. That is why Setup looked for both before anything else (step 1 there: the launches that still run, and '
      + 'what another runner tagged)')
      && !said('resume').includes('A call that returned took its servers with it'),
      'the resume is not told that a call that returned took its servers with it');
    // The phase restores and changes nothing: InferPilot may still turn its answer down. The report of a resumed
    // run that went on writes the resume into the ledger, and knows such a run by Setup's entry.
    check(said('resume').includes('Change nothing, in the run directory or in the checkout: InferPilot has not accepted your answer yet, and a resume it '
      + 'turns down must leave the run as it found it.')
      && said('resume').includes('Write nothing of this to the ledger: the report of a resumed run that went on records the resume there (PHASE=report), '
        + 'once InferPilot has accepted it.')
      && !/Append to the ledger/.test(said('resume')) && !/^7\. /m.test(phaseSection(read('roles', 'director.md'), 'resume')),
      'PHASE=resume writes nothing, the ledger included');
    check(said('report').includes('A run resumed from Verify that went on (its `phases` have Setup\'s `resumed` entry, which names the commit): append to '
      + 'the ledger that the run was resumed from Verify, on which commit, and why its Verify had had no result (the earlier report and the ledger say). '
      + 'PHASE=resume wrote nothing, so a resume InferPilot turned down has no such entry, and leaves the run directory as it found it.'),
      'the report of a resumed run that went on records the resume in the ledger');
    const entryOf = (r) => (given(r, 'director:report').phases || []).filter((ph) => ph.phase === 'Setup' && ph.verdict === 'resumed').map((ph) => ph.summary);
    const wentOn = await resumedOn(stateOf(silent));
    const turnedDown = await resumedOn(stateOf(untagged));
    check(ended(wentOn) === 'ready_for_review at PR' && entryOf(wentOn).length === 1 && /^Verify again on \S+: WP1/.test(entryOf(wentOn)[0])
      && ended(turnedDown) === 'blocked at Setup' && entryOf(turnedDown).length === 0 && entryOf(silent).length === 0,
      `that entry is in the phases the report is given, with the commit, and in those of no other run: ${JSON.stringify([entryOf(wentOn), entryOf(turnedDown)])}`);
    check(read('README.md').includes('It names the calls of the run that timed out as well (`timed_out_calls`) and says whether the run\'s processes carry the '
      + 'runner\'s tag (`run_tagged`): after a call that timed out, a run without the tag is not resumed |')
      && read('README.zh-CN.md').includes('它还记录这次运行里超时的调用（`timed_out_calls`），以及这次运行的进程是否带有 runner 的标记（`run_tagged`）：有调用超时、又没有标记的运行不能续跑 |')
      && read('README.md').includes('so does a call that timed out in a run started through Claude Code\'s Workflow tool, where nothing shows whether that '
        + 'call\'s agent has ended); such a run\'s `next.rerun_with` says so')
      && read('README.zh-CN.md').includes('通过 Claude Code 的 Workflow 工具启动的运行里如果有调用超时，也停下：无从得知那次调用的 agent 是否已经结束）；这样的运行会在'),
      'both READMEs say which run is not resumed after a call that timed out');
  }],
  ['feature: a Verify that ended without a result offers to run Verify again in the same run directory, on the task as the run validated it', async () => {
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const given = (r, key) => (r.calls.find((c) => c.key === key) || { ins: {} }).ins;
    const asRunner = (args, rr) => ({ ...args, ...rr, ...(rr.answers ? { answers: { ...(args.answers || {}), ...rr.answers } } : {}) });
    const unfinished = { 'verify_engineer:verify': () => null };
    // A task given in plain words: the Intake reads its model, its scripts, its workload and its harness in them.
    const words = { request: 'bring sglang#41 to AMD on /models/m: 8192 tokens in, 1024 out, 64 at a time' };
    const read = { mode: 'feature', task: 'sglang#41', goal: 'the port passes its gates', model_path: '/models/m', server_script: '/s/server.sh',
      client_script: '/s/client.sh', workload: { isl: 8192, osl: 1024, conc: 64 }, harness: { CONTEXT_LENGTH: 8192 } };
    const reading = (def) => ({ 'intake:define': (ins) => ({ status: 'ready', task_def: { ...def, ...ins.given }, questions: [] }) });
    const first = await run(words, { ...reading(read), ...unfinished });
    const rr = first.result.next.rerun_with || {};
    check(ended(first) === 'blocked at Verify' && rr.resume_from === 'verify' && rr.run_dir === RUN && rr.stop_after === '' && rr.request === ''
      && eqList(Object.fromEntries(Object.keys(read).map((k) => [k, rr[k]])), read) && rr.framework_dir === '/tmp/sglang' && !rr.answers,
      `the rerun is the definition the run validated, as fields, with no request to read again: ${ended(first)}, ${JSON.stringify(rr)}`);
    // The run started from the same arguments plus that calls no Intake. Read a second time, the words could come
    // to another concurrency: the resume would stop for a workload the user never changed.
    const otherwise = reading({ ...read, workload: { ...read.workload, conc: 32 } });
    const recorded = { 'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), task_definition: first.result.task_def }) };
    const second = await run(asRunner(words, rr), { ...otherwise, ...recorded });
    check(!second.keys.includes('intake:define') && ended(second) === 'ready_for_review at PR'
      && eqList(given(second, 'verify_engineer:verify').workload, read.workload) && given(second, 'verify_engineer:verify').task === read.task,
      `the run started from it reads no request, and is held to run.json as the task the run validated: ${ended(second)}, ${second.keys.slice(0, 3)}`);
    // The gate the task asked for (stress) is part of the task the run validated: the rerun carries it, and the run
    // started from it is held to it. Its Verify is given the gate, and owes G3's result as the run's own did.
    const loaded = { mode: 'feature', task: 't', stress: ' True ', client_script: '/s/client.sh' };
    const stressed = await run(loaded, unfinished);
    const sr = stressed.result.next.rerun_with || {};
    check(ended(stressed) === 'blocked at Verify' && sr.resume_from === 'verify' && sr.stress === true && stressed.result.task_def.stress === true,
      `the rerun of a run with G3 on carries the gate, as the word the run recorded: ${ended(stressed)}, stress ${JSON.stringify(sr.stress)}`);
    const itsRun = { 'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), task_definition: stressed.result.task_def }) };
    const g3Round = { 'verify_engineer:verify': (ins, n) => ({ ...DEFAULTS['verify_engineer:verify'](ins, n),
      gates: { G0: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q)', G3: G3_PASS } }) };
    const onG3 = await run(asRunner(loaded, sr), { ...itsRun, ...g3Round });
    check(ended(onG3) === 'ready_for_review at PR' && given(onG3, 'verify_engineer:verify').stress === true,
      `the run started from it goes on with the gate: ${ended(onG3)}, ${JSON.stringify(onG3.result.phases.at(-1))}`);
    const dropped = await run({ ...asRunner(loaded, sr), stress: false }, { ...itsRun, ...g3Round });
    check(ended(dropped) === 'blocked at Setup' && !dropped.keys.includes('verify_engineer:verify')
      && dropped.result.phases.some((p) => p.phase === 'Setup' && p.summary.includes('(stress not as its run.json has them)')),
      `and with the gate turned off since, it is no run of that task: ${ended(dropped)}, ${JSON.stringify(dropped.result.phases.at(-1))}`);
    // A resumed run goes on with the goal its run had, none where it had none. Where its own Verify has no result
    // either, a goal an earlier answer named does not come back with the answers: it is cleared there too. Answers
    // given as a JSON string are carried whole, so that the others are not lost with it.
    const ungoaled = { 'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins),
      task_definition: Object.fromEntries(Object.entries(ins.task_def).filter(([k]) => k !== 'goal')) }) };
    const asText = { mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, answers: JSON.stringify({ goal: 'another goal', platform: 'MI355X' }) };
    const bare = await run(asText, { ...ungoaled, ...unfinished });
    const br = bare.result.next.rerun_with || {};
    check(ended(bare) === 'blocked at Verify' && br.resume_from === 'verify' && br.goal === '' && br.platform === 'MI355X'
      && eqList(br.answers, { goal: null, platform: 'MI355X' }),
      `a goal the run did not have is cleared where the answer gave it, and the other answers stay: ${ended(bare)}, ${JSON.stringify(br)}`);
    const goalless = await run(asRunner(asText, br), ungoaled);
    check(ended(goalless) === 'ready_for_review at PR' && !given(goalless, 'director:setup').goal && !('goal' in goalless.result.task_def)
      && given(goalless, 'director:setup').platform === 'MI355X'
      && goalless.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'resumed' && !p.summary.includes('not the run\'s')),
      `and the run that goes on is given none: ${ended(goalless)}, ${JSON.stringify(goalless.result.task_def)}`);
    // A stop the run was to make at Verify or after it is still ahead of the run that goes on, which keeps it:
    // without it that run would go on to Performance, hours of measurement the user never asked for.
    const plain = await run({ mode: 'feature', task: 't' }, unfinished);
    check(ended(plain) === 'blocked at Verify' && plain.result.next.say.startsWith('Verify ended without a result: the verify engineer returned nothing')
      && plain.result.next.rerun_with.stop_after === '', `a run with no stop goes on to its end, and the result says why it is offered: ${plain.result.next.say}`);
    for (const [stop, kept] of [['Verify', 'Verify'], ['performance', 'Performance'], ['Review', 'Review']]) {
      const s = await run({ mode: 'feature', task: 't', stop_after: stop }, unfinished);
      check(s.result.stopped_at === 'Verify' && s.result.next.rerun_with.stop_after === kept,
        `a stop after ${kept} holds for the run that goes on: ${JSON.stringify(s.result.next.rerun_with)}`);
    }
    let verifying = false;
    const named = await run({ mode: 'feature', task: 't' }, { 'verify_engineer:verify': () => { verifying = true; return null; } },
      { control: () => (verifying ? { stop_after: 'Performance' } : {}) });
    check(named.result.next.rerun_with.stop_after === 'Performance',
      `so does one the control file named while Verify ran: ${JSON.stringify(named.result.next.rerun_with)}`);
    let mapped = false;
    const lifted = await run({ mode: 'feature', task: 't', stop_after: 'Recon' }, { ...unfinished,
      'analyst:recon': (ins) => { mapped = true; return DEFAULTS['analyst:recon'](ins); },
    }, { control: () => (mapped ? { stop_after: '' } : {}) });
    check(lifted.result.stopped_at === 'Verify' && lifted.result.next.rerun_with.stop_after === '',
      `a stop before Verify, which the control file lifted, is behind that run: ${lifted.result.stopped_at} ${JSON.stringify(lifted.result.next.rerun_with)}`);
    const held = await run({ mode: 'feature', task: 't', stop_after: 'Verify' }, unfinished);
    const goesOn = await run({ mode: 'feature', task: 't', stop_after: 'Verify', ...held.result.next.rerun_with });
    check(goesOn.result.status === 'stopped' && goesOn.result.stopped_at === 'Verify' && !goesOn.keys.includes('perf_engineer:perf_eval'),
      `and the run that goes on stops where the first was to: ${goesOn.result.status} at ${goesOn.result.stopped_at}`);
    const failed = await run({ mode: 'feature', task: 't', max_investigate_rounds: 0 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2', failure_class: 'accuracy' }] }),
    });
    check(failed.result.stopped_at === 'Verify' && !failed.result.next.rerun_with, 'a measured failure is not offered again as it is');
    const readme = (name) => readFileSync(path.join(INFERPILOT, name), 'utf8');
    check(readme('README.md').includes('such a run\'s `next.rerun_with` says so, and gives the task as the run validated it, field by field |')
      && readme('README.zh-CN.md').includes('这样的运行会在 `next.rerun_with` 里给出这一项，并逐个字段给出它确认过的任务定义 |'),
      'both READMEs say what the rerun of such a run carries');
  }],
  ['setup: a run resumed from Verify has its settings compared with their boundaries and as the harness renders them; the task and the goal stay the run\'s', async () => {
    const resumed = (mode, extra, args = {}) => run({ mode, task: 't', resume_from: 'verify', run_dir: RUN, ...args }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), ...extra(ins) }) });
    const saved = (fields) => (ins) => ({ task_definition: { ...ins.task_def, ...fields } });
    const stoppedFor = (r, what) => r.result.status === 'blocked' && r.result.stopped_at === 'Setup' && !r.keys.includes('verify_engineer:verify')
      && r.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.includes(what));
    const split = await resumed('feature', saved({ harness: { DATASET: 'prompts.jsonl,SEED:2' } }),
      { harness: { DATASET: 'prompts.jsonl', SEED: 2 } });
    check(stoppedFor(split, '(harness not as its run.json has them)'), `a comma in a path is not a second setting: ${split.result.status}`);
    const load = { input_len: 8192, output_len: 1024, concurrency: 64 };
    const nested = await resumed('feature', saved({ workload: { ...load, dataset: 'a,dataset_seed:2' } }),
      { workload: { ...load, dataset: 'a', dataset_seed: 2 }, client_script: '/s/client.sh' });
    check(stoppedFor(nested, '(workload not as its run.json has them)'), `nor in a workload: ${nested.result.status}`);
    const flagOff = await resumed('feature', saved({ harness: { TOP_P: false } }), { harness: { TOP_P: '' } });
    check(stoppedFor(flagOff, '(harness not as its run.json has them)'), `a flag false renders 0, an empty line the default: ${flagOff.result.status}`);
    for (const [why, was, now] of [['a flag false and 0 render the same line', { PREFIX_CACHE: false }, { PREFIX_CACHE: 0 }],
      ['a flag true and 1', { PREFIX_CACHE: true }, '{"PREFIX_CACHE": "1"}'], ['a list and its items', { CONCS: [1, 8] }, { CONCS: '1 8' }],
      ['a line set to nothing, as "" or as null', { TP: 4, SEED: '' }, { TP: '4', SEED: null }], ['no harness and an empty one', {}, '']]) {
      const same = await resumed('feature', saved({ harness: was }), { harness: now });
      check(same.result.status === 'ready_for_review', `${why}: ${same.result.status}`);
    }
    // What the renderer keeps apart stays apart: accuracy.sh sends no reasoning effort for an empty line and its
    // default for an unset one, and a path's last space is part of the file's name.
    for (const [why, was, now] of [['a line set to nothing is a setting, and no unset line', { REASONING_EFFORT: '' }, {}],
      ['also next to other lines', { TP: 4, SEED: '' }, { TP: '4' }],
      ['a space at the end of a path is part of it', { DATASET_PATH: '/d/prompts.jsonl ' }, { DATASET_PATH: '/d/prompts.jsonl' }]]) {
      const differs = await resumed('feature', saved({ harness: was }), { harness: now });
      check(stoppedFor(differs, '(harness not as its run.json has them)'), `${why}: ${differs.result.status} at ${differs.result.stopped_at}`);
    }
    // So is any other string: the run takes a model or a script from the path as given, spaces included.
    for (const [key, was, now] of [['model_path', '/models/m ', '/models/m'], ['client_script', '/s/client.sh', '/s/client.sh '],
      ['accuracy_script', ' /s/accuracy.sh', '/s/accuracy.sh']]) {
      const moved = await resumed('feature', saved({ [key]: was }), { [key]: now });
      check(stoppedFor(moved, `(${key} not as its run.json has them)`), `${key} with a space is another path: ${moved.result.status} at ${moved.result.stopped_at}`);
    }
    const inLoad = await resumed('feature', saved({ workload: { ...load, dataset: '/d/a.jsonl ' } }),
      { workload: { ...load, dataset: '/d/a.jsonl' }, client_script: '/s/client.sh' });
    check(stoppedFor(inLoad, '(workload not as its run.json has them)'), `nor is a data set's path in a workload trimmed: ${inLoad.result.status}`);
    // What "false" or a list of one means inside a workload is its client's to say: there a value stays what it is.
    for (const [why, was, now] of [['"false" is a value, and no empty one', { dataset: 'false' }, { dataset: '' }],
      ['a list of one is not its item', { concurrencies: [8] }, { concurrencies: 8 }], ['null is no empty string', { dataset: null }, { dataset: '' }]]) {
      const inside = await resumed('feature', saved({ workload: { ...load, ...was } }), { workload: { ...load, ...now }, client_script: '/s/client.sh' });
      check(stoppedFor(inside, '(workload not as its run.json has them)'), `inside a workload, ${why}: ${inside.result.status} at ${inside.result.stopped_at}`);
    }
    const digits = await resumed('feature', saved({ workload: { ...load, concurrency: '64' } }), { workload: JSON.stringify(load), client_script: '/s/client.sh' });
    check(digits.result.status === 'ready_for_review', `a number written as its digits, in a workload given as a string, is the same workload: ${digits.result.status}`);
    // The fields with a meaning of their own keep it: a flag is on or off, and apply_prs a list also for one PR.
    const ownForms = await resumed('feature', saved({ held_out: 'True', guards: '', apply_prs: '["#46329"]' }), { held_out: true, apply_prs: '#46329' });
    check(ownForms.result.status === 'ready_for_review', `a flag and a list written another way are the same task: ${ownForms.result.status} at ${ownForms.result.stopped_at}`);
    // InferPilot's template is one answer however the word was written, and no path.
    const templated = { workload: '{"isl":8000,"osl":1000,"conc":32}' };
    const sameTemplate = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, ...templated, client_script: ' Template ' }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), task_definition: { ...ins.task_def, client_script: 'template' } }),
      'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }),
    });
    check(sameTemplate.result.status === 'ready_for_review', `the template taken again is the same client: ${sameTemplate.result.status} at ${sameTemplate.result.stopped_at}`);
    const goal = await resumed('feature', saved({ goal: 'no accuracy loss: also gpqa_diamond' }), { goal: 'quick check' });
    const v = goal.calls.find((c) => c.key === 'verify_engineer:verify');
    const pe = goal.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(v && v.ins.goal === 'no accuracy loss: also gpqa_diamond' && pe && pe.ins.goal === v.ins.goal,
      `Verify and Performance get the goal the run had, with the data sets it names: ${v && v.ins.goal}`);
    check(goal.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'resumed'
      && p.summary.includes('the goal it was given is not the run\'s, which stays as run.json has it')), 'and the run says so');
    const other = await resumed('feature', saved({ task: 'sglang#1: speculative decoding' }), { task: 'sglang#2: another port' });
    const review = other.calls.find((c) => c.key === 'reviewer:review');
    check(other.calls.find((c) => c.key === 'verify_engineer:verify').ins.task === 'sglang#1: speculative decoding'
      && review && review.ins.task === 'sglang#1: speculative decoding', `the task stays the one the run directory is about: ${review && review.ins.task}`);
    // The result names the task and the goal the run worked on: its task definition is no longer the one given.
    check(other.result.task_def.task === 'sglang#1: speculative decoding'
      && other.calls.find((c) => c.key === 'director:resume').ins.task_def.task === 'sglang#2: another port',
      `the result's task definition names the run's task, and the director was given this run's to hold against it: ${other.result.task_def.task}`);
    check(goal.result.task_def.goal === 'no accuracy loss: also gpqa_diamond', `and the run's goal: ${goal.result.task_def.goal}`);
    // Every run has a task, and Setup records it: a run.json without one lost it, and the task given now would
    // take its place, with the spec and the design of another feature.
    for (const [why, lost] of [['has no task', (ins) => Object.fromEntries(Object.entries(ins.task_def).filter(([k]) => k !== 'task'))],
      ['has an empty one', (ins) => ({ ...ins.task_def, task: ' ' })], ['has null for it', (ins) => ({ ...ins.task_def, task: null })]]) {
      const untasked = await resumed('feature', (ins) => ({ task_definition: lost(ins) }), { task: 'sglang#2: another port' });
      check(stoppedFor(untasked, 'run.json records no task'), `a run.json that ${why}: ${untasked.result.status} at ${untasked.result.stopped_at}`);
    }
    const unchanged = await resumed('feature', () => ({}), { goal: 'as before' });
    check(unchanged.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'resumed' && !p.summary.includes('not the run\'s')),
      'a goal that is the run\'s is not reported as another');
    // A run that had no goal records none: one named now would have Verify and Performance run data sets and
    // guards the run never did.
    const noGoal = await resumed('feature', (ins) => ({ task_definition: Object.fromEntries(Object.entries(ins.task_def).filter(([k]) => k !== 'goal')) }),
      { goal: 'no accuracy loss: also gpqa_diamond' });
    const nv = noGoal.calls.find((c) => c.key === 'verify_engineer:verify');
    const np = noGoal.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(nv && !nv.ins.goal && np && !np.ins.goal, `a run that had no goal is given none: ${nv && JSON.stringify(nv.ins.goal)}`);
    check(noGoal.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'resumed'
      && p.summary.includes('the goal it was given is not the run\'s, which stays as run.json has it (no goal)')), 'and the run says so');
    check(!('goal' in noGoal.result.task_def) && noGoal.result.task_def.task === 't',
      `nor does the result's task definition name the goal given now: ${JSON.stringify(noGoal.result.task_def.goal)}`);
    // A resume that is turned down is about its run as well: its report is written into the run's own directory,
    // and with the result it names the run's task and goal, not the ones this run was given. What is compared with
    // run.json stays what this run was given.
    const theirs = { task: 'sglang#1: speculative decoding', goal: 'no accuracy loss: also gpqa_diamond' };
    const asked = { task: 'sglang#2: another port', goal: 'quick check' };
    const told = (r) => (r.calls.find((c) => c.key === 'director:report') || { ins: {} }).ins;
    const about = (r, id) => told(r).task === id.task && (told(r).goal || '') === (id.goal || '')
      && r.result.task_def.task === id.task && (r.result.task_def.goal || '') === (id.goal || '');
    const movedOn = await resumed('feature', (ins) => ({ ...saved(theirs)(ins), head_ok: false, head: 'c_later' }), asked);
    check(stoppedFor(movedOn, 'the branch is no longer the commit') && about(movedOn, theirs),
      `a resume that stops for a moved branch reports and returns the run's task and goal: ${JSON.stringify([told(movedOn).task, told(movedOn).goal, movedOn.result.task_def])}`);
    check(stoppedFor(movedOn, '(its head: c_later); a changed branch is verified in a run of its own'), 'and the stop names the head the branch is at');
    check(stoppedFor(await resumed('perf', saved({ mode: 'feature' })), '(mode not as its run.json has them)'),
      'a run directory of another mode is not resumed as this one');
    const otherModel = await resumed('perf', saved({ ...theirs, model_path: '/models/other' }), asked);
    check(stoppedFor(otherModel, '(model_path not as its run.json has them)') && about(otherModel, theirs) && told(otherModel).model_path === '/models/m'
      && otherModel.calls.find((c) => c.key === 'director:resume').ins.task_def.task === asked.task,
      `one that would measure otherwise is still held against what it was given, and is about its run: ${JSON.stringify([told(otherModel).task, told(otherModel).model_path])}`);
    const ungoaled = await resumed('feature', (ins) => ({ task_definition: Object.fromEntries(Object.entries({ ...ins.task_def, task: theirs.task })
      .filter(([k]) => k !== 'goal')), spec_path: '' }), asked);
    check(stoppedFor(ungoaled, 'records no feature_spec.md') && about(ungoaled, { task: theirs.task }),
      `a run that had no goal has none in the report of its resume either: ${JSON.stringify([told(ungoaled).goal, ungoaled.result.task_def])}`);
    // Setup stops a resume before the director restores anything (what it checks before its smoke): it returns
    // the task and the goal run.json has, and the run is about them from there.
    const preflight = (more) => run({ mode: 'feature', resume_from: 'verify', run_dir: RUN, ...asked }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'fail', gpu_ids: '',
        baseline: 'the checkout is not clean: python/sglang/srt/server.py', ...more }) });
    const dirty = await preflight({ run_task: theirs.task, run_goal: theirs.goal });
    check(stoppedFor(dirty, 'the checkout is not clean') && !dirty.keys.includes('director:resume') && about(dirty, theirs),
      `a resume that Setup stops reports and returns the run's task and goal: ${JSON.stringify([told(dirty).task, told(dirty).goal, dirty.result.task_def])}`);
    const dirtyBare = await preflight({ run_task: theirs.task, run_goal: '' });
    check(stoppedFor(dirtyBare, 'the checkout is not clean') && about(dirtyBare, { task: theirs.task }),
      `with no goal where the run had none: ${JSON.stringify([told(dirtyBare).goal, dirtyBare.result.task_def])}`);
    // A Setup that does not say whose they are leaves them as given: there is nothing else to name.
    const unread = await preflight({});
    check(stoppedFor(unread, 'the checkout is not clean') && about(unread, asked),
      `a Setup that read no task leaves the run with the one it was given: ${JSON.stringify([told(unread).task, unread.result.task_def.task])}`);
    const halfSaid = await preflight({ run_task: theirs.task });
    check(about(halfSaid, { task: theirs.task, goal: asked.goal }), `and a goal it does not speak of as given: ${JSON.stringify(told(halfSaid).goal)}`);
    // Only a run resumed from Verify has a run to be about.
    const fromStart = await run({ mode: 'feature', ...asked }, { 'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'fail',
      gpu_ids: '', baseline: 'the checkout is not clean', run_task: theirs.task, run_goal: theirs.goal }) });
    check(about(fromStart, asked), `a run of the task is about the task it was given: ${JSON.stringify(fromStart.result.task_def.task)}`);
    // What the resume restores goes over Setup's word, where the two differ.
    const corrected = await run({ mode: 'perf', resume_from: 'verify', run_dir: RUN, ...asked }, {
      'director:setup': () => ({ ...DEFAULTS['director:setup'](), run_task: 'sglang#3: not this one', run_goal: 'nor this' }),
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), ...saved(theirs)(ins) }) });
    check(corrected.result.status === 'ready_for_review' && about(corrected, theirs)
      && corrected.calls.find((c) => c.key === 'verify_engineer:verify').ins.task === theirs.task,
      `the definition the resume restores decides: ${JSON.stringify([told(corrected).task, told(corrected).goal])}`);
    const setupDoc = readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8').replace(/\s+/g, ' ');
    check(setupDoc.includes('Return the two as `run_task` and `run_goal`, as the file has them (an empty `run_goal` where it has none), also when a check above fails')
      && setupDoc.includes('A run resumed from Verify adds `"run_task"` and `"run_goal"`, the task and the goal of the run it resumes (step 1)'),
      'the director is told to return the task and the goal of the run a resume goes on with');
    const doc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8'), 'resume').replace(/\s+/g, ' ');
    check(doc.includes('A `run.json` without its `task` lost it, as every run has one: return the definition as it is there, never with the task '
      + 'you were given in its place, and the resume stops'), 'the director gives back a run.json without its task as it is');
  }],
  ['setup: a run resumed from Verify stops without the records Verify reads; no package left is a state of its own', async () => {
    const resumed = (mode, extra) => run({ mode, task: 't', resume_from: 'verify', run_dir: RUN }, {
      'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), ...extra }) });
    const stoppedFor = (r, what) => r.result.status === 'blocked' && r.result.stopped_at === 'Setup' && !r.keys.includes('verify_engineer:verify')
      && r.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'fail' && p.summary.includes(what));
    check(stoppedFor(await resumed('feature', { spec_path: '' }), 'records no feature_spec.md'), 'a feature without its spec has no acceptance matrix');
    check(stoppedFor(await resumed('feature', { design_path: '' }), 'records no design.md'), 'nor, without its design, a test plan');
    check(stoppedFor(await resumed('perf', { analysis_path: '' }), 'records no perf_analysis.md'),
      'a perf run without its analysis has no plan for Verify and no path check for Performance');
    const analysed = (await resumed('perf', {})).calls.find((c) => c.key === 'verify_engineer:verify');
    check(analysed && analysed.ins.analysis_path === `${RUN}/perf_analysis.md`, `with it, Verify is given the analysis the run had: ${analysed && analysed.ins.analysis_path}`);
    // A package recorded without its name or its commit is one the run directory lost: left out, Verify and
    // Review would be given fewer packages than the run verified.
    const whole = DEFAULTS['director:resume']({ mode: 'feature' }).verified_work_packages;
    for (const [what, entry] of [['its commit', { wp: 'WP2', commit: '', evidence: 'ok' }], ['its name', { wp: '', commit: 'c_WP2', evidence: 'ok' }]]) {
      const partial = await resumed('feature', { verified_work_packages: [whole[0], entry] });
      check(stoppedFor(partial, 'records a verified work package without its name or its commit'),
        `a package recorded without ${what} is not dropped from the list: ${partial.result.status} at ${partial.result.stopped_at}`);
    }
    check(stoppedFor(await resumed('feature', { verified_work_packages: [{ wp: 'WP1', commit: '' }] }), 'records no verified work package'),
      'and a list with no whole entry records none');
    const rejected = { id: 'O2', owner: 'kernel_workflow', status: 'rejected', retries: 1 };
    const kernelOnly = await resumed('perf', { verified_work_packages: [], handoffs: [rejected], head: 'c_revert' });
    check(kernelOnly.keys.includes('verify_engineer:verify') && kernelOnly.result.stopped_at !== 'Setup',
      `a kernel-only plan whose integration was reverted is verified again: ${kernelOnly.result.status} at ${kernelOnly.result.stopped_at}`);
    check(kernelOnly.result.phases.some((p) => p.phase === 'Setup' && p.summary.includes('no work package left, its kernel integration reverted')),
      'and the run says what it verifies');
    check(stoppedFor(await resumed('perf', { verified_work_packages: null, handoffs: [rejected] }), 'records no verified work package'),
      'packages the run directory does not record are not none');
    check(stoppedFor(await resumed('perf', { verified_work_packages: [] }), 'records no verified work package'), 'an empty list without a kernel hand-off');
    check(stoppedFor(await resumed('feature', { verified_work_packages: [], handoffs: [rejected] }), 'records no verified work package'),
      'or outside perf');
    const setup = (await run({ mode: 'perf', task: 'p', apply_prs: ['#46329', '#46400'] })).calls.find((c) => c.key === 'director:setup');
    check(JSON.stringify(setup.ins.apply_prs) === '["#46329","#46400"]', `Setup is given apply_prs, which it records in run.json: ${JSON.stringify(setup.ins.apply_prs)}`);
    const one = (await run({ mode: 'perf', task: 'p', apply_prs: '#46329' })).calls.find((c) => c.key === 'architect:perf_plan');
    check(JSON.stringify(one.ins.apply_prs) === '["#46329"]', 'and the plan the same list');
    const ported = (await run({ mode: 'feature', task: 't', apply_prs: ['#46329'] })).calls.find((c) => c.key === 'director:setup');
    check(eqList(ported.ins.apply_prs, ['#46329']), `a feature's Setup is given it as well, for the run.json a resume is held to: ${JSON.stringify(ported.ins.apply_prs)}`);
    // An issue or a ci task's apply_prs is another thing: the word to run a pull request's code on this machine,
    // which what the Intake read into a request is not. No role of such a run is handed the field itself, whoever
    // gave it. Its roles are given the pull requests the task names, to look up (named_prs), and the ones the
    // user's own word approves (approved_prs), as they are without a resume.
    const asRead = (mode) => ({ 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read',
      task_def: { ...ins.given, mode, task: 'i', apply_prs: ['#40872'] } }) });
    for (const mode of ['issue', 'ci']) {
      for (const [how, r, approved] of [
        ['the Intake read in a request', await run({ mode, task: 'i', request: 'the crash at TP8; someone opened 40872 for it' }, asRead(mode)), []],
        ['the field names', await run({ mode, task: 'i', apply_prs: ['#40872'] }), mode === 'issue' ? ['#40872'] : []],
      ]) {
        const roles = r.calls.filter((c) => !c.key.startsWith('intake:'));
        const handed = roles.filter((c) => 'apply_prs' in c.ins).map((c) => c.key);
        const first = (roles.find((c) => c.key === 'director:setup') || { ins: {} }).ins;
        check(roles.length > 3 && !handed.length && eqList(first.named_prs, ['#40872']) && eqList(first.approved_prs || [], approved),
          `mode=${mode}: no role is handed the apply_prs ${how}, only what it names and what the user's word approves: ${
            JSON.stringify([roles.length, handed, first.named_prs, first.approved_prs])}`);
      }
    }
    const doc = readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8').replace(/\s+/g, ' ');
    check(doc.includes('first check, reading only, everything the resume needs (PHASE=resume, steps 1 to 5)')
      && doc.includes('the verified work packages, each with its commit, '
        + 'its spec and design (`feature`), its analysis (`perf`), the claim its Performance was to judge (a `feature`\'s with the spec\'s yes or no on '
        + 'whether it is a cost the user stated), and `known_issues.json`, `handoffs.json` and `run_state.json`')
      && doc.includes('run no smoke, so that nothing is measured'), 'Setup checks everything a resume needs before its smoke');
    // A feature is measured against its baseline: a Setup that skipped the smoke takes its resume no further.
    const skip = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), baseline_status: 'skip', baseline: 'no baseline: the base does not start' }) };
    const featureSkipped = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN }, skip);
    check(featureSkipped.result.status === 'blocked' && featureSkipped.result.stopped_at === 'Setup' && !featureSkipped.keys.includes('director:resume'),
      `a feature's resume does not go on from a Setup that measured no baseline: ${featureSkipped.result.status} at ${featureSkipped.result.stopped_at}`);
    // run.json is what the resume is held against: a Setup that wrote this run's inputs there would compare them with themselves.
    check(doc.includes('A run resumed from Verify changes nothing in `RUN_DIR/run.json`, at this step or at a later one, and reads its `task` and its `goal` there'),
      'Setup leaves run.json as the run it resumes wrote it');
    // A resume stopped at Setup because an earlier call still runs must not take the worktree that call measures on.
    const report = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8'), 'report').replace(/\s+/g, ' ');
    check(report.includes('A run that reused a run directory (`resume_run_dir`) and stopped at Setup leaves it where it is')
      && report.includes('a call of the run it resumes that has not ended (Setup, step 1) may be measuring on it still'),
      'the report of a resume that stopped at Setup leaves the baseline worktree');
    const stoppedReport = featureSkipped.calls.find((c) => c.key === 'director:report');
    check(stoppedReport && stoppedReport.ins.resume_run_dir === RUN && stoppedReport.ins.stopped_at === 'Setup',
      `and is told that it is one: ${stoppedReport && JSON.stringify([stoppedReport.ins.resume_run_dir, stoppedReport.ins.stopped_at])}`);
    // A script edited in place keeps its path, so the settings compare equal: Setup holds each against the copy
    // the run kept, before its smoke, and renders nothing again from a harness file that may have changed too.
    check(doc.includes('Check that every script the task names by its path (`server_script`, `client_script`, `accuracy_script`), '
      + 'one that lies in the run directory too (Spec\'s fallback client, where the user took it), '
      + 'is still, byte for byte, the copy the run\'s Setup put in `RUN_DIR/scripts/task/`')
      && doc.includes('A script with no copy there fails the check as well')
      && doc.includes('copy the task\'s scripts, one that lies in the run directory '
        + 'like any other (Spec\'s fallback client, where the user took it), to `RUN_DIR/scripts/task/` for the record, '
        + 'which a run resumed from Verify holds them against')
      && doc.includes('what the file at it holds, Setup held against the run\'s copy before its smoke'),
      'a script edited in place since the run is not the one the run measured with, wherever it lies');
    check(!doc.includes('from outside the run directory'), 'no script the task names is left out of that check for where it lies');
    check(doc.includes('measures what the one `run.json` recorded did, which still has its `task`')
      && doc.includes('`known_issues.json`, `handoffs.json` and `run_state.json`, every hand-off whole (step 5 there)'),
      'and Setup looks for the task in run.json and for whole hand-offs before its smoke as well');
    check(doc.includes('Nor does it render or write again a script the run has (step 3): it goes on with those in `RUN_DIR/scripts/` as they are, '
      + 'the ones the run measured with') && doc.includes('a `harness` file, a cookbook page or a template changed since is not read for them'),
      'and what a harness file holds now is not rendered into the scripts the run measured with');
    // Such a Setup stopped before its smoke, with no GPUs pinned and no scripts returned: the run stops for what it found.
    const edited = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, client_script: '/s/client.sh' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'fail', gpu_ids: '',
        baseline: 'client_script is not the copy in scripts/task: /s/client.sh was edited after the run' }) });
    check(stoppedFor(edited, 'client_script is not the copy in scripts/task') && !edited.keys.includes('director:resume')
      && edited.result.run_dir === RUN,
      `the stop says what Setup found, not what it did not get to: ${JSON.stringify(edited.result.phases.filter((p) => p.phase === 'Setup'))}`);
    // Spec's fallback client lies in the run directory, and is the task's client all the same once the user took it.
    const ownClient = `${RUN}/scripts/fallback_client.sh`;
    const editedInRun = await run({ mode: 'feature', task: 't', resume_from: 'verify', run_dir: RUN, client_script: ownClient }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'fail', gpu_ids: '',
        baseline: `client_script is not the copy in scripts/task: ${ownClient} was edited after the run` }) });
    check(stoppedFor(editedInRun, `${ownClient} was edited after the run`) && !editedInRun.keys.includes('director:resume')
      && !editedInRun.keys.includes('perf_engineer:perf_eval'), `nor is the fallback client the user took, edited where it lies: ${editedInRun.result.status}`);
    check(doc.includes('one that timed out is not cancelled, and its agent may still be running and start more servers, which idle GPUs do not show')
      && doc.includes('one that timed out was not cancelled, and its agent may be at work still. That is why Setup looked for both before anything else')
      && !doc.includes('its servers went with the call'), 'a timed-out Verify is not taken for gone');
    check(doc.includes('run it in the `container` too, when that is set, through `docker exec -e INFERPILOT_RUN_TAG`'),
      'the scan run in the container is given this run\'s tag, without which its own processes read as another run\'s');
    check(doc.includes('`verified_work_packages` is `[]` only when the report says none was left')
      && doc.includes('The `task` and the `goal` stay the ones `run.json` has') && doc.includes('a run that had no goal has none now')
      && doc.includes('a flag `false` is `0`, not an unset line') && doc.includes('a line set to nothing is not an unset one either')
      && doc.includes('A path, like any other string, is compared as written')
      && doc.includes('`"false"` is no empty value in it, and a list of one is not its item')
      && doc.includes('A package whose name or commit it does not record is returned with that field empty, never left out')
      && doc.includes('A `feature` without its spec or its design, or a `perf` run without its analysis, stops'),
      'the director is told what each of these restores or stops');
    // What Performance judges is what a phase returned: it is written word for word in a row of that phase's
    // record and read from that row, so a resume measures the claim the run had.
    const read = (...p) => readFileSync(path.join(INFERPILOT, ...p), 'utf8');
    const said = (role, phase) => phaseSection(read('roles', `${role}.md`), phase).replace(/\s+/g, ' ');
    for (const [record, rows, by, writes] of [
      ['feature_spec.md', ['performance claim', 'the claim is a cost the user stated'], said('director', 'spec'),
        ['Write `perf_claim` word for word in the spec\'s *performance claim* row (`none` when the feature claims none), '
          + 'and in the row under it whether it is a cost the user stated']],
      ['perf_analysis.md', ['claim'], said('architect', 'perf_plan'), ['with `perf_claim` word for word in its *claim* row']],
    ]) {
      const template = read('templates', record).split('\n');
      check(rows.every((row) => template.some((l) => l.startsWith(`| ${row} | `))) && writes.every((w) => by.includes(w)),
        `${record}: the phase writes its claim word for word, in a row of its own`);
    }
    const restore = said('director', 'resume');
    check(restore.includes('word for word from the row its phase wrote it in: the *performance claim* row of '
      + '`feature_spec.md`, the *claim* row of the Plan in `perf_analysis.md`')
      && restore.includes('A row that says `none` is no claim')
      && restore.includes('as the row under the claim in `RUN_DIR/feature_spec.md` says (*the claim is a cost the user stated*: `yes` or `no`)'),
      'and a resume takes it from that row');
    check(restore.includes('empty where the record has no such row, never the claim as the rest of the record words it')
      && !restore.includes('a record written before it had'), 'a claim whose row is missing is not put together from the rest of the record');
  }],
  ['next: an issue or a ci run whose Verify ended without a result ends blocked, and is offered no run from Verify', async () => {
    for (const mode of ['issue', 'ci']) {
      const r = await run({ mode, task: 't' }, { 'verify_engineer:verify': () => null });
      const n = r.result.next || {};
      check(r.result.status === 'blocked' && r.result.stopped_at === 'Verify' && n.rerun_with === undefined
        && n.say === `Blocked at Verify: the verify engineer returned nothing. The report: ${RUN}/run_report.md. Fix what it names, or change the task, then run it again.`,
        `mode=${mode}: the result is the plain blocked one, since no run of this mode is resumed from Verify: ${JSON.stringify(n)}`);
      const report = r.calls.find((c) => c.key === 'director:report');
      check(report && eqList(report.ins.run_state, { verify_unfinished: true, timed_out_calls: [], run_tagged: true }),
        `mode=${mode}: its report is given that Verify ended without a result all the same: ${report && JSON.stringify(report.ins.run_state)}`);
    }
  }],
  ['agents: a timed-out call is not retried and goes on the attention list', async () => {
    const r = await run({ mode: 'feature', task: 't', agent_retries: 3, agent_timeout_ms: 100 }, {
      'verify_engineer:verify': async () => {
        await new Promise((resolve) => setTimeout(resolve, 400));
        return { all_pass: true, failures: [] };
      },
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Verify', `status ${r.result.status}`);
    check(r.keys.filter((k) => k === 'verify_engineer:verify').length === 1, 'a timed-out call is not run twice');
    check(r.result.attention.some((a) => String(a.call).startsWith('verify_engineer') && a.issue.includes('may still be running')),
      `attention: ${JSON.stringify(r.result.attention)}`);
    const report = r.calls.find((c) => c.key === 'director:report');
    check(report && report.ins.run_state.verify_unfinished === true && (r.result.next.rerun_with || {}).resume_from === 'verify',
      `a Verify that timed out ended without a result: its report says so, and its result offers to run Verify again: ${JSON.stringify(r.result.next.rerun_with)}`);
  }],
  ['agents: a timed-out implement or unit call starts no further round and no rollback', async () => {
    const slow = (ans) => async (ins) => {
      await new Promise((resolve) => setTimeout(resolve, 400));
      return ans(ins);
    };
    for (const role of ['implementer:implement', 'test_engineer:unit']) {
      const r = await run({ mode: 'feature', task: 't', agent_timeout_ms: 100 }, {
        [role]: slow(role === 'implementer:implement'
          ? (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py' })
          : () => ({ unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '' })),
      });
      check(r.result.status === 'blocked' && r.result.stopped_at === 'Implement', `${role}: status ${r.result.status}`);
      check(r.keys.filter((k) => k === 'implementer:implement').length === 1, `${role}: the work package gets no second round`);
      check(!r.keys.includes('implementer:rollback'), `${role}: no rollback while the timed-out agent may still run`);
      check(r.result.phases.some((p) => p.phase === 'Implement' && p.summary.includes('timed out')), `${role}: the stop says why`);
      check(r.result.attention.some((a) => String(a.call).startsWith(role.split(':')[0]) && a.issue.includes('may still be running')),
        `${role}: attention ${JSON.stringify(r.result.attention)}`);
    }
  }],
  ['agents: a failed call is retried, and the retry checks what the first one left', async () => {
    const r = await run({ mode: 'feature', task: 't', agent_retries: 2 }, {
      'verify_engineer:verify': (ins, n) => (n === 1 ? { verdict: 'not the schema' } : { all_pass: true, failures: [] }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const calls = r.calls.filter((c) => c.key === 'verify_engineer:verify');
    check(calls.length === 2 && !calls[0].prompt.includes('This is attempt') && calls[1].prompt.includes('This is attempt 2'),
      'the second attempt is told to check what the first left');
  }],
  ['setup: the GPUs Setup pins reach every later role; the user\'s GPUs win', async () => {
    const picked = await run({ mode: 'feature', task: 't' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'pass', worktree: `${RUN}/wt`, gpu_ids: '4,5',
        ...BASELINE, accuracy_script: `${RUN}/scripts/accuracy.sh` }),
    });
    const later = picked.calls.filter((c) => !['director:setup', 'intake:define'].includes(c.key));
    check(later.length > 5 && later.every((c) => c.ins.gpu_ids === '4,5'), 'every role after Setup sees gpu_ids=4,5');
    check(later[0].prompt.includes('HIP_VISIBLE_DEVICES'), 'roles are told to export HIP_VISIBLE_DEVICES');
    const given = await run({ mode: 'feature', task: 't', gpu_ids: '2' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'pass', gpu_ids: '6,7',
        ...BASELINE, accuracy_script: `${RUN}/scripts/accuracy.sh` }),
    });
    check(String(given.calls.find((c) => c.key === 'verify_engineer:verify').ins.gpu_ids) === '2', 'the user\'s GPUs win');
    const none = await run({ mode: 'issue', task: 'i' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'skip', gpu_ids: '' }),
    });
    check(none.result.status === 'blocked' && none.result.stopped_at === 'Setup', `no GPUs pinned: ${none.result.status}`);
  }],
  ['lock: while another task holds the machine, a run ends busy and creates nothing', async () => {
    const busy = { lock: 'busy', run_dir: '', baseline_status: 'skip', gpu_ids: '',
      notes: 'held by /x/exp/perf_dsv41 (container fangyuan) since 09:12; release: scripts/run_lock.py release --force' };
    for (const mode of ['feature', 'issue', 'ci', 'perf']) {
      const r = await run({ mode, task: 't' }, { 'director:setup': () => busy });
      check(r.result.status === 'busy' && r.result.stopped_at === 'Setup' && eqList(r.keys, ['director:setup']),
        `${mode}: ${r.result.status}, calls ${r.keys}`);
      check(r.result.run_dir === '' && r.result.phases[0].summary.includes('release --force'), `${mode}: the holder is reported`);
    }
    const scan = await run({ mode: 'scan' }, {
      'scout:collect': () => ({ lock: 'busy', run_dir: '', candidates_path: '', notes: 'held by /x/exp/issue_41299' }),
    });
    check(scan.result.status === 'busy' && eqList(scan.keys, ['scout:collect']), `scan: ${scan.result.status}`);
    const setup = (await run({ mode: 'issue', task: 'i' })).calls.find((c) => c.key === 'director:setup');
    check(String(setup.ins.lock_idle_hours) === '24', `idle hours for the lock, twice the longest call with its most time: ${setup.ins.lock_idle_hours}`);
  }],
  ['image: a task on an image other than the newest daily one stops at Setup to ask; image_ok=true goes on', async () => {
    const older = (ins) => (ins.image_ok ? undefined : {
      lock: 'skipped', run_dir: '', baseline_status: 'skip', gpu_ids: '',
      image: { current: 'rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261105', wanted: 'rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261109', verdict: 'older' } });
    const ok = { lock: 'acquired', run_dir: RUN, baseline_status: 'pass', baseline: '3/3 runs within spread', branch: 'inferpilot/task',
      worktree: '/sgl-workspace/sglang', gpu_ids: '0,1' };
    for (const mode of ['feature', 'issue', 'ci', 'perf']) {
      const asked = await run({ mode, task: 't' }, { 'director:setup': older });
      check(asked.result.status === 'needs_input' && asked.result.stopped_at === 'Setup' && eqList(asked.keys, ['director:setup']),
        `${mode}: asks before anything is created: ${asked.result.status}, calls ${asked.keys}`);
      check(asked.result.questions[0].field === 'image_ok' && asked.result.questions[0].question.includes('20261109'),
        `${mode}: the question names the newest image`);
    }
    const goes = await run({ mode: 'issue', task: 't', answers: { image_ok: true } },
      { 'director:setup': (ins) => (ins.image_ok ? ok : older(ins)) });
    check(goes.result.status !== 'needs_input' && goes.calls.find((c) => c.key === 'director:setup').ins.image_ok === true,
      `answers={"image_ok": true} runs on: ${goes.result.status}`);
    const named = await run({ mode: 'issue', task: 't', image: 'rocm/sgl-dev:v0.5.22-rocm10-mi35x-20261021' });
    check(named.calls.find((c) => c.key === 'director:setup').ins.image === 'rocm/sgl-dev:v0.5.22-rocm10-mi35x-20261021',
      'a named image reaches Setup');
  }],
  ['pr: a fix is checked on the latest main before its pull request, and one main no longer needs gets none', async () => {
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const prPhase = (r) => r.result.phases.filter((p) => p.phase === 'PR');
    const onMain = `${RUN}/recheck/python/sglang/__init__.py`;
    const onMainTest = `${RUN}/recheck/test/registered/amd/test_x.py`;
    const passes = { on_main: 'passes', main: 'abc1234', main_import: onMain, test_path: onMainTest, evidence: 'the reproduction passes 6 of 6',
      left_running: '' };
    for (const mode of ['issue', 'ci']) {
      // Still failing there: the pull request is prepared, and the run record says what the check showed.
      const still = await run({ mode, task: 't' });
      const order = still.keys.filter((k) => k.startsWith('pr_engineer:') || k === 'reviewer:review' || k === 'verify_engineer:recheck').join();
      check(still.result.status === 'ready_for_review' && order === 'reviewer:review,verify_engineer:recheck,pr_engineer:pr',
        `${mode}: the check comes after the review and before the pull request, and is the verify engineer's: ${order}`);
      const rc = still.calls.find((c) => c.key === 'verify_engineer:recheck');
      check(rc.ins.extra_gates.length === 1 && rc.ins.extra_gates[0].gate === (mode === 'issue' ? 'issue_repro' : 'failing_test')
        && !!rc.ins.extra_gates[0].cmd, `${mode}: it is given the fix's own gate and its command: ${JSON.stringify(rc.ins.extra_gates)}`);
      check(rc.ins.time_limit_min > 0 && !Number.isNaN(Date.parse(rc.ins.deadline_utc)),
        `${mode}: and its limit, with the moment it ends: ${rc.ins.time_limit_min} min, ${rc.ins.deadline_utc}`);
      check(prPhase(still).some((p) => p.verdict === 'recheck'
        && p.summary === 'main at f00dfeed still fails without the fix. the reproduction fails 3 of 3 on the latest main, as before'),
        `${mode}: the run record says the latest main still fails, and on what runs: ${JSON.stringify(prPhase(still))}`);
      check(still.result.phases.filter((p) => p.phase === 'PR' && p.verdict === 'pass').length === 1, `${mode}: and the phase is one phase`);
      // Main fixed it while the run worked on it: nothing to propose.
      const gone = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => ({ ...passes, fixed_by: '#51234' }) });
      check(gone.result.status === 'fixed_on_main' && gone.result.stopped_at === 'PR' && !gone.keys.includes('pr_engineer:pr')
        && !gone.result.pr && gone.result.fixed_by === '#51234', `${mode}: a failure main no longer shows gets no pull request: ${ended(gone)}`);
      check(prPhase(gone).some((p) => p.verdict === 'fixed_on_main'
        && p.summary === 'main at abc1234 no longer fails without the fix: fixed by #51234; no pull request is prepared. the reproduction passes 6 of 6'),
        `${mode}: the run record names the commit of main, what fixed it and the runs: ${JSON.stringify(prPhase(gone))}`);
      check(!(gone.result.next.user || []).some((x) => /push/.test(x)), `${mode}: and the user is given nothing to push`);
      check(gone.keys.includes('director:report') && (mode === 'ci' || gone.keys.includes('issue_triager:reply')),
        `${mode}: the run still reports${mode === 'issue' ? ', and the issue still gets its reply' : ''}`);
      const unnamed = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => passes });
      check(unnamed.result.status === 'fixed_on_main' && !unnamed.result.fixed_by, `${mode}: the fix that did it need not be named: ${ended(unnamed)}`);
      // Dropping a verified fix needs proof: the commit, the runs, and the framework imported from that commit's worktree.
      for (const [lacks, answer] of [
        ['the commit of main it ran on; the runs it rests on; the framework imported from the worktree', { on_main: 'passes', left_running: '' }],
        ['the commit of main it ran on', { ...passes, main: '' }],
        ['the runs it rests on', { ...passes, evidence: ' ' }],
        ['it was imported from /wt/python/sglang/__init__.py', { ...passes, main_import: '/wt/python/sglang/__init__.py' }],
        ['the framework imported from the worktree of that commit', { ...passes, main_import: `${RUN}/recheck/../../wt/python/sglang/__init__.py` }],
        ['it was imported from a path the check did not record', { ...passes, main_import: undefined }],
      ]) {
        const thin = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => answer });
        check(thin.result.status === 'ready_for_review' && thin.keys.includes('pr_engineer:pr') && !thin.result.fixed_by
          && prPhase(thin).some((p) => p.verdict === 'recheck' && p.summary.includes('Not counted: the pull request is prepared')
            && lacks.split('; ').every((x) => p.summary.includes(x))),
          `${mode}: "passes" without ${lacks} drops no fix: ${ended(thin)}, ${JSON.stringify(prPhase(thin).map((p) => p.summary))}`);
      }
      check(gone.result.recheck.main === 'abc1234' && gone.result.recheck.main_import === onMain && gone.result.recheck.evidence === passes.evidence,
        `${mode}: the whole answer is kept for the report and the reply to be checked against: ${JSON.stringify(gone.result.recheck)}`);
      // The gate ran the fixed tree, a test main now skips, an import error: nothing is decided, and the run says why.
      const unsure = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => ({ on_main: 'inconclusive', main: 'abc1234',
        evidence: 'main now skips the test on rocm720: the failure may be hidden', left_running: '' }) });
      check(unsure.result.status === 'ready_for_review' && unsure.keys.includes('pr_engineer:pr')
        && prPhase(unsure).some((p) => p.verdict === 'recheck'
          && p.summary === 'the check on main at abc1234 decided nothing: the pull request is prepared. main now skips the test on rocm720: the failure may be hidden'),
        `${mode}: an inconclusive check prepares the pull request and keeps its reason: ${JSON.stringify(prPhase(unsure))}`);
      // No answer is not a reason to drop a verified fix; what the check left on the GPUs is stopped first.
      const silent = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => null });
      const stops = silent.calls.filter((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'recheck');
      check(silent.result.status === 'ready_for_review' && stops.length === 1
        && silent.keys.indexOf('pr_engineer:pr') > silent.keys.lastIndexOf('verify_engineer:gpus')
        && prPhase(silent).some((p) => p.verdict === 'recheck' && /was not run again on the latest main.*what it left was stopped$/.test(p.summary)),
        `${mode}: without an answer the pull request is prepared once what the check left is stopped: ${ended(silent)}`);
      const busy = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => null,
        'verify_engineer:gpus': (ins) => (ins.round === 'recheck' ? { in_use: 'GPU 1: VRAM 12%, pids 777', env_changed: '' } : { in_use: '' }) });
      check(busy.result.status === 'ready_for_review' && prPhase(busy).some((p) => /another job uses a pinned GPU: GPU 1/.test(p.summary)),
        `${mode}: another job on a GPU is said, and stops nothing, as before a Verify round: ${ended(busy)}`);
      const unknown = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => null,
        'verify_engineer:gpus': (ins) => (ins.round === 'recheck' ? null : { in_use: '' }) });
      check(unknown.result.status === 'blocked' && unknown.result.stopped_at === 'PR' && !unknown.keys.includes('pr_engineer:pr')
        && unknown.result.attention.some((a) => a.call === 'verify_engineer:recheck' && /may have left its servers running/.test(a.issue))
        && prPhase(unknown).some((p) => p.verdict === 'fail' && /The fix is verified and on /.test(p.summary)),
        `${mode}: where what it left cannot be stopped or checked, no pull request is prepared next to it: ${ended(unknown)}`);
      // The check installs nothing in place, and one that left no answer cannot say that it did not: what the same
      // call finds changed in the image and cannot put back stops the run before the pull request's checks run in it.
      const dirty = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => null,
        'verify_engineer:gpus': (ins) => ({ in_use: '', env_changed: ins.round === 'recheck' ? 'aiter 0.1.9 in place of 0.1.7' : '' }) });
      check(dirty.result.status === 'blocked' && dirty.result.stopped_at === 'PR' && !dirty.keys.includes('pr_engineer:pr')
        && dirty.result.attention.some((a) => a.call === 'verify_engineer:recheck' && /left the image's environment changed.*aiter 0\.1\.9/.test(a.issue))
        && prPhase(dirty).some((p) => p.verdict === 'fail' && /an image other than the one the fix was verified in\. The fix is verified and on /.test(p.summary)),
        `${mode}: an image the check left changed gets no pull request prepared in it: ${ended(dirty)}`);
      const clean = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => null,
        'verify_engineer:gpus': () => ({ in_use: '', env_changed: '' }) });
      check(clean.result.status === 'ready_for_review' && clean.keys.includes('pr_engineer:pr'),
        `${mode}: one that is as recorded stops nothing: ${ended(clean)}`);
      // An answer that does not say whether the image is as recorded is no answer: silence is not a clean image.
      const unsaid = await run({ mode, task: 't' }, { 'verify_engineer:recheck': () => null, 'verify_engineer:gpus': () => ({ in_use: '' }) });
      check(unsaid.result.status === 'blocked' && unsaid.result.stopped_at === 'PR' && !unsaid.keys.includes('pr_engineer:pr')
        && unsaid.result.attention.some((a) => a.call === 'verify_engineer:recheck' && /or the image changed/.test(a.issue))
        && prPhase(unsaid).some((p) => p.verdict === 'fail' && /on the GPUs and in the image could not be stopped or checked/.test(p.summary)),
        `${mode}: a cleanup that leaves env_changed out prepares no pull request: ${ended(unsaid)}`);
      // The record of the image's packages is this invocation's: the check and the cleanup after it get the same
      // path, which no earlier invocation's record in the same run directory has.
      const rcIns = (silent.calls.find((c) => c.key === 'verify_engineer:recheck') || { ins: {} }).ins;
      const record = rcIns.env_record || '';
      check(new RegExp(`^${RUN}/recheck_env\\.[0-9a-z]+\\.txt$`).test(record) && stops[0].ins.env_record === record,
        `${mode}: the check and its cleanup are given one record of this invocation: ${record} / ${stops[0].ins.env_record}`);
      // Before an ordinary Verify round the same role checks the GPUs alone, and is asked nothing of the image.
      const before = silent.calls.find((c) => c.key === 'verify_engineer:gpus' && c.ins.round !== 'recheck');
      check(before && !('env_record' in before.ins), `${mode}: an ordinary GPU check is given no record: ${before && JSON.stringify(Object.keys(before.ins).filter((k) => k.startsWith('env')))}`);
    }
    // A test the fix corrected is still the fixed one when it is collected from the task worktree: for a failing test, the
    // test file is from main too. An issue's reproduction has no such file.
    for (const [test, why] of [['/wt/test/registered/amd/test_x.py', 'it was collected from /wt/test/registered/amd/test_x.py'],
      [undefined, 'it was collected from a path the check did not record']]) {
      const fixedTest = await run({ mode: 'ci', task: 'c' }, { 'verify_engineer:recheck': () => ({ ...passes, test_path: test }) });
      check(fixedTest.result.status === 'ready_for_review' && fixedTest.keys.includes('pr_engineer:pr') && fixedTest.result.recheck.on_main === 'inconclusive'
        && prPhase(fixedTest).some((p) => p.verdict === 'recheck' && p.summary.includes(why)),
        `ci: "passes" with the test from ${test || 'nowhere it names'} drops no fix: ${ended(fixedTest)}`);
      const repro = await run({ mode: 'issue', task: 'i' }, { 'verify_engineer:recheck': () => ({ ...passes, test_path: test }) });
      check(repro.result.status === 'fixed_on_main', `issue: a reproduction is not a test file of the tree: ${ended(repro)}`);
    }
    // An answer that does not say whether anything is left running is not one that says nothing is: it is no answer.
    const mute = await run({ mode: 'issue', task: 'i' }, { 'verify_engineer:recheck': () => ({ ...passes, left_running: undefined }) });
    check(mute.result.status === 'ready_for_review' && !mute.result.fixed_by
      && mute.calls.some((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'recheck'),
      `an answer without left_running is not taken, and what the check may have left is stopped first: ${ended(mute)}`);
    // What the check started and could not stop is still on the GPUs, whatever it found: nothing is prepared next to it.
    for (const verdict of ['fails', 'inconclusive', 'passes']) {
      const held = await run({ mode: 'issue', task: 'i' }, { 'verify_engineer:recheck': () => ({ ...passes, on_main: verdict,
        left_running: 'the server of run 4, pid 4242, on GPU 0-7' }) });
      check(held.result.status === 'blocked' && held.result.stopped_at === 'PR' && !held.keys.includes('pr_engineer:pr') && !held.result.fixed_by
        && held.result.attention.some((a) => a.call === 'verify_engineer:recheck' && a.issue.includes('pid 4242'))
        && prPhase(held).some((p) => p.verdict === 'fail' && /could not stop what it started \(the server of run 4/.test(p.summary)),
        `a check (${verdict}) that could not stop what it started stops the run before the pull request: ${ended(held)}`);
    }
    // The number a performance problem's fix must restore is the reproduction's to state: the check gets it, and main has to reach it.
    const perfIssue = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'performance', action: 'reproduce', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
      'issue_triager:reproduce': () => ({ reproduced: true, repro_cmd: 'bash repro.sh', perf_claim: 'decode tok/s back to 2400 at c32', evidence: '1900 tok/s' }) });
    const told = perfIssue.calls.find((c) => c.key === 'verify_engineer:recheck');
    check(told && told.ins.claim === 'decode tok/s back to 2400 at c32', `the check is given the number to restore: ${told && told.ins.claim}`);
    const plainIssue = (await run({ mode: 'issue', task: 'i' })).calls.find((c) => c.key === 'verify_engineer:recheck');
    check(!plainIssue.ins.claim, `any other fix has no number for main to reach: ${JSON.stringify(plainIssue.ins.claim)}`);
    // A reproduction that was granted more time is run again with as much.
    const soak = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:reproduce': (ins, n) => (n === 1 ? { reproduced: false, repro_cmd: 'bash repro.sh', evidence: 'arm 1 of 3 clean', needs_min: 500 }
        : { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'arm 3 failed' }) });
    const soaked = soak.calls.find((c) => c.key === 'verify_engineer:recheck');
    check(soak.result.status === 'ready_for_review' && soaked.ins.time_limit_min === 500,
      `the check has the time the reproduction was granted: ${soaked.ins.time_limit_min} min`);
    const usual = (await run({ mode: 'issue', task: 'i' })).calls.find((c) => c.key === 'verify_engineer:recheck');
    check(usual.ins.time_limit_min === 360, `and the reproduction's own limit otherwise: ${usual.ins.time_limit_min} min`);
    // A Verify round's grant is the verify engineer's own, so the check has it too. The days a round with G3 is
    // given are that round's alone: the check and the GPU checks run no G3, and one of them that stalls must not
    // hold the run for days. They have at most what any round could have been granted, twice its limit.
    const askedFor = (min) => ({ 'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, failures: [], needs_min: min }
      : DEFAULTS['verify_engineer:verify']()) });
    const roundLimits = (r) => r.calls.filter((c) => c.key === 'verify_engineer:verify').map((c) => c.ins.time_limit_min);
    const longer = await run({ mode: 'issue', task: 'i' }, askedFor(500));
    const longerCheck = longer.calls.find((c) => c.key === 'verify_engineer:recheck');
    check(eqList(roundLimits(longer), [360, 500]) && longerCheck.ins.time_limit_min === 500,
      `the check has the time a Verify round was granted: ${longerCheck.ins.time_limit_min} min`);
    const g3 = await run({ mode: 'issue', task: 'i', stress: true, server_script: '/s/server.sh', client_script: '/s/client.sh' }, askedFor(9210));
    const g3Check = g3.calls.find((c) => c.key === 'verify_engineer:recheck');
    check(eqList(roundLimits(g3), [360, 9210]) && g3.result.status === 'ready_for_review' && g3Check.ins.time_limit_min === 720,
      `the days of a round with G3 are the round's alone, and the check has twice a round's limit: ${g3Check.ins.time_limit_min} min`);
    // A fix that asked for G3 is held to its result as a feature is: a round accepted without it is not taken,
    // and nothing is checked on the latest main for a pull request that will not be made.
    const noG3 = await run({ mode: 'issue', task: 'i', stress: true, server_script: '/s/server.sh', client_script: '/s/client.sh' },
      { 'verify_engineer:verify': () => ({ all_pass: true, gates: { G2: 'pass', G3: 'not run: not asked' }, failures: [] }) });
    check(noG3.result.status === 'blocked' && noG3.result.stopped_at === 'Verify' && !noG3.keys.includes('verify_engineer:recheck')
      && noG3.result.phases.some((p) => p.phase === 'Verify' && p.summary.startsWith('stress is on, and the round was accepted without G3\'s result')),
      `a fix with stress on is not accepted without G3's result either: ${noG3.result.status} at ${noG3.result.stopped_at}`);
    // A check that timed out is not cancelled and may launch again: the run stops, and starts nothing next to it.
    const slow = await run({ mode: 'issue', task: 'i', agent_timeout_ms: 100 }, { 'verify_engineer:recheck': async () => {
      await new Promise((resolve) => setTimeout(resolve, 400));
      return passes;
    } });
    check(slow.result.status === 'blocked' && slow.result.stopped_at === 'PR' && !slow.keys.includes('pr_engineer:pr')
      && !slow.calls.some((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'recheck')
      && slow.result.attention.some((a) => a.call === 'verify_engineer:recheck' && /timed out/.test(a.issue))
      && prPhase(slow).some((p) => p.verdict === 'fail' && /timed out and may still be running on the GPUs/.test(p.summary)),
      `a check that timed out stops the run before the pull request, and its late answer is not used: ${ended(slow)}`);
    // An existing fix PR that merged while the run verified it is found the same way.
    const existing = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872'],
        triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
      'verify_engineer:recheck': () => ({ ...passes, fixed_by: '#40872' }) });
    check(existing.result.status === 'fixed_on_main' && existing.result.fixed_by === '#40872' && !existing.keys.includes('pr_engineer:pr'),
      `an existing fix PR that merged meanwhile ends the run the same way: ${ended(existing)}`);
    // A feature or a performance task has no failure for main to have fixed.
    for (const mode of ['feature', 'perf']) {
      const r = await run({ mode, task: 't' });
      check(r.result.status === 'ready_for_review' && !r.keys.includes('verify_engineer:recheck'), `${mode}: no check, as before: ${ended(r)}`);
    }
    // A repair round of the PR phase does not check again: the check is made once, before the first.
    const repaired = await run({ mode: 'issue', task: 'i' }, {
      'pr_engineer:pr': (ins, n) => (n === 1
        ? { ...DEFAULTS['pr_engineer:pr'](), lint_pass: false, work_packages: [{ id: 'PR1', goal: 'lint', kind: 'framework', files: [], test: 't', depends_on: [] }] }
        : DEFAULTS['pr_engineer:pr']()) });
    check(repaired.result.status === 'ready_for_review' && repaired.keys.filter((k) => k === 'verify_engineer:recheck').length === 1
      && repaired.keys.filter((k) => k === 'pr_engineer:pr').length === 2, `a repair round does not check again: ${ended(repaired)}`);
  }],
  ['pr: what the PR engineer finds missing goes back through implement, verify and review', async () => {
    const r = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': (ins, n) => (n === 1
        ? { branch: 'inferpilot/task', lint_pass: false, feature_off_final: true, content_unchanged: true, pr_body_path: `${RUN}/pr_body.md`,
          leak_scan_findings: [], launch_checked: true, work_packages: [WP('H1', { goal: 'register the new test in test/registered' })] }
        : { branch: 'inferpilot/task', lint_pass: true, feature_off_final: true, content_unchanged: true, pr_body_path: `${RUN}/pr_body.md`,
          leak_scan_findings: [], launch_checked: true }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const afterPr = r.phases.slice(r.phases.indexOf('PR'));
    check(eqList(afterPr, ['PR', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases after the first PR: ${afterPr}`);
    check(r.result.done.some((d) => d.wp === 'H1'), 'the hygiene package was verified');
    const changed = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': () => ({ branch: 'inferpilot/task', lint_pass: true, feature_off_final: true, content_unchanged: false,
        pr_body_path: `${RUN}/pr_body.md`, leak_scan_findings: [], launch_checked: true, work_packages: [WP('H2')] }),
    });
    check(changed.result.status === 'blocked' && changed.result.stopped_at === 'PR', `a branch that changed after review: ${changed.result.status}`);
    check(changed.keys.filter((k) => k === 'implementer:implement').length === 1, 'no loop on a branch that changed after review');
    const clean = { branch: 'inferpilot/task', lint_pass: true, feature_off_final: true, content_unchanged: true, pr_body_path: `${RUN}/pr_body.md`,
      leak_scan_findings: [], launch_checked: true };
    const leaky = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': (ins, n) => (n === 1
        ? { ...clean, leak_scan_findings: ['test/x.py:12 /home/alice/model'], work_packages: [WP('H3', { goal: 'take the local path out of the test' })] }
        : { ...clean, leak_scan_findings: [], diff_stat: '3 files, +40/-2' }),
    });
    check(leaky.result.status === 'ready_for_review' && leaky.result.done.some((d) => d.wp === 'H3'),
      `a leak goes back as a work package: ${leaky.result.status}`);
    const launch = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': (ins, n) => (n === 1 ? { ...clean, launch_checked: false, work_packages: [WP('H4')] } : { ...clean, launch_checked: true }),
    });
    check(launch.result.status === 'ready_for_review' && launch.result.done.some((d) => d.wp === 'H4'),
      `a launch command that fails goes back as a work package: ${launch.result.status}`);
    const lacking = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': (ins, n) => (n === 1 ? { ...clean, work_packages: [WP('H5', { goal: 'drop the refactor of shared code' })] } : clean),
    });
    check(lacking.result.status === 'ready_for_review' && lacking.result.done.some((d) => d.wp === 'H5'),
      `a work package with every check true is made too: ${lacking.result.status}`);
    const finding = 'a1b2c3d4e5 docs/x.md:3 /home/alice/run';
    const kept = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': () => ({ ...clean, leak_scan_findings: [finding] }),
    });
    const reported = kept.calls.find((c) => c.key === 'director:report');
    check(kept.result.status === 'blocked' && (kept.result.pr.leak_scan_findings || [])[0] === finding
      && !!reported && (reported.ins.leak_scan_findings || [])[0] === finding,
      `a leak the PR stopped on stays in the result and reaches the report: ${kept.result.status}`);
    const left = await run({ mode: 'ci', task: 'c' }, {
      'pr_engineer:pr': () => ({ ...clean, work_packages: [WP('H6', { goal: 'drop the refactor of shared code' })] }),
    });
    const told = left.calls.find((c) => c.key === 'director:report');
    check(left.result.status === 'blocked' && ((left.result.pr.work_packages || [])[0] || {}).id === 'H6'
      && !!told && ((told.ins.pr_work_packages || [])[0] || {}).id === 'H6',
      `what the second PR round still lacks stays in the result and reaches the report: ${left.result.status}`);
  }],
  ['stop_after: every mode stops after Setup; a phase the mode lacks is asked about', async () => {
    for (const mode of ['issue', 'ci', 'perf']) {
      const r = await run({ mode, task: 't', stop_after: 'Setup' });
      check(r.result.status === 'stopped' && r.result.stopped_at === 'Setup' && r.keys.at(-2) === 'director:report',
        `${mode}: ${r.result.status} at ${r.result.stopped_at}`);
      check(r.result.next.say.startsWith('Stopped after Setup, as stop_after asked.'), `${mode}: ${r.result.next.say}`);
    }
    check(asks(await run({ mode: 'feature', task: 't', stop_after: 'Reproduce' }), 'stop_after'), 'Reproduce is not a feature phase');
    check(asks(await run({ mode: 'ci', task: 't', stop_after: 'Reproduce' }), 'stop_after'), 'Reproduce is not a ci phase');
    const measured = await run({ mode: 'ci', task: 't', stop_after: 'Performance' });
    check(measured.result.status === 'stopped' && measured.result.stopped_at === 'Performance' && !measured.keys.includes('reviewer:review'),
      `a ci fix is measured, and the run can stop after it: ${measured.result.status} at ${measured.result.stopped_at}`);
    const ok = await run({ mode: 'issue', task: 'i', stop_after: 'reproduce' });
    check(ok.result.status === 'stopped' && ok.result.stopped_at === 'Reproduce', `case does not matter: ${ok.result.status}`);
  }],
  ['stop_after: the control file moves the stop while the run goes on; now stops at the next boundary', async () => {
    const moved = await run({ mode: 'feature', task: 't' }, undefined, { control: () => ({ stop_after: 'Spec' }) });
    check(moved.result.status === 'stopped' && moved.result.stopped_at === 'Spec', `moved: ${moved.result.status} at ${moved.result.stopped_at}`);
    check(moved.lines.some((l) => l === '[inferpilot] control: stop_after=spec'), 'the change is logged');
    check(moved.result.next.say.startsWith('Stopped after Spec, as the control file asked.')
      && moved.result.phases.some((p) => p.phase === 'Spec' && p.verdict === 'stopped' && p.summary === 'the control file asked: stop_after=spec'),
    `the result says the control file asked for the stop: ${moved.result.next.say}`);
    let verifying = false;
    const now = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': () => {
        verifying = true;
        return { all_pass: false, failures: [{ gate: 'G2' }] };
      },
    }, { control: () => (verifying ? { stop_after: 'now' } : {}) });
    check(now.result.status === 'stopped' && now.result.stopped_at === 'Verify', `now: ${now.result.status} at ${now.result.stopped_at}`);
    check(!now.keys.includes('investigator:investigate') && now.keys.includes('director:report'),
      'now during a failing Verify stops before Investigate, and the report still runs');
    const told = now.calls.find((c) => c.key === 'director:report');
    check(told && told.ins.phases.some((p) => p.verdict === 'stopped' && p.summary === 'the control file asked: stop_after=now'),
      'the report hears that the control file asked for the stop');
    let reviewed = false;
    const inLoop = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': () => {
        reviewed = true;
        return { verdict: 'changes_requested', findings: [{ severity: 'major', issue: 'x' }], work_packages: [WP('R9')],
          review_path: `${RUN}/review.md` };
      },
    }, { control: () => (reviewed ? { stop_after: 'Verify' } : {}) });
    check(inLoop.result.status === 'stopped' && inLoop.result.stopped_at === 'Verify' && !inLoop.keys.includes('pr_engineer:pr')
      && inLoop.keys.filter((k) => k === 'verify_engineer:verify').length === 2,
    `a stop named during the review repair round ends the run after its Verify: ${inLoop.result.status} at ${inLoop.result.stopped_at}`);
    let reviewing = false;
    const past = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': () => {
        reviewing = true;
        return DEFAULTS['reviewer:review']();
      },
    }, { control: () => (reviewing ? { stop_after: 'Spec' } : {}) });
    check(past.result.status === 'ready_for_review'
      && past.lines.includes('[inferpilot] control: stop_after=spec; the run is past Spec and stops there only if it comes back to it'),
    `a stop the run is past is named as such, and the run goes on: ${past.result.status}`);
    let designing = false;
    const resumed = await run({ mode: 'feature', task: 't', resume_from: 'implement', run_dir: RUN }, {
      'architect:design': (ins) => {
        designing = true;
        return DEFAULTS['architect:design'](ins);
      },
    }, { control: () => (designing ? { stop_after: 'Spec' } : {}) });
    check(resumed.result.status === 'ready_for_review'
      && resumed.lines.includes('[inferpilot] control: stop_after=spec; the run is past Spec and stops there only if it comes back to it'),
    `a resumed run is past the stops of the run it resumes: ${resumed.result.status}`);
    let again = false;
    const checkedNow = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': (ins, n) => (n === 1
        ? { verdict: 'changes_requested', findings: [{ severity: 'major', issue: 'x' }], work_packages: [WP('R9')], review_path: `${RUN}/review.md` }
        : DEFAULTS['reviewer:review']()),
      'verify_engineer:verify': (ins, n) => {
        again = n === 2;
        return DEFAULTS['verify_engineer:verify']();
      },
    }, { control: () => (again ? { stop_after: 'Verify' } : {}) });
    check(checkedNow.result.status === 'stopped' && checkedNow.result.stopped_at === 'Verify'
      && checkedNow.lines.includes('[inferpilot] control: stop_after=verify'),
    `a stop named while the run passes that phase again is not behind it: ${checkedNow.result.status} at ${checkedNow.result.stopped_at}`);
    const cleared = await run({ mode: 'issue', task: 'i', stop_after: 'Setup' }, undefined, { control: () => ({ stop_after: '' }) });
    check(cleared.result.stopped_at !== 'Setup' && cleared.phases.includes('Triage'), `cleared: ${cleared.result.status}`);
    const bad = await run({ mode: 'ci', task: 'c', stop_after: 'Verify' }, undefined, { control: () => ({ stop_after: 'Reproduce' }) });
    check(bad.lines.some((l) => /stop_after=reproduce is not a phase of mode=ci; the stop stays verify/.test(l))
      && bad.result.status === 'stopped' && bad.result.stopped_at === 'Verify', `a phase the mode lacks keeps the stop: ${bad.result.stopped_at}`);
  }],
  ['stop_after: a stop asked for now still runs the closing phases, Spinoff among them, without confirming leads', async () => {
    const lead = { title: 'tokenizer test fails on main', observed: '3/3 KeyError', reproduce: 'pytest test_tokenizer.py' };
    let verifying = false;
    const r = await run({ mode: 'feature', task: 't', confirm_leads: true }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
        unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
      'verify_engineer:verify': () => {
        verifying = true;
        return { all_pass: false, failures: [{ gate: 'G2' }] };
      },
    }, { control: () => (verifying ? { stop_after: 'now' } : {}) });
    check(r.result.status === 'stopped' && r.result.stopped_at === 'Verify', `now with a lead: ${r.result.status} at ${r.result.stopped_at}`);
    const sp = r.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(sp && r.keys.includes('director:report'), 'Spinoff and the report run after a stop asked for now');
    check(sp && sp.ins.confirm_leads === false && (sp.ins.confirm_skipped || []).some((x) => /stop/.test(x)),
      `no lead is run on the GPUs after a stop asked for now: ${JSON.stringify(sp && [sp.ins.confirm_leads, sp.ins.confirm_skipped])}`);
    let preparing = false;
    const last = await run({ mode: 'feature', task: 't', confirm_leads: true }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
        unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
      'pr_engineer:pr': () => {
        preparing = true;
        return DEFAULTS['pr_engineer:pr']();
      },
    }, { control: () => (preparing ? { stop_after: 'now' } : {}) });
    const spLast = last.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(last.result.status === 'ready_for_review' && spLast && spLast.ins.confirm_leads === false,
      `now during the last phase, which goes straight to the closing phases, runs no lead either: ${JSON.stringify(spLast && spLast.ins.confirm_leads)}`);
    let tuning = false;
    const kernel = await run({ mode: 'feature', task: 't', ...CMD }, {
      ...withKernelHandoff('hot op'),
      'kernel_liaison:run': (ins) => {
        tuning = true;
        return DEFAULTS['kernel_liaison:run'](ins);
      },
    }, { control: () => (tuning ? { stop_after: 'now' } : {}) });
    const statuses = (hs) => (hs || []).map((h) => h.status).join();
    const reported = kernel.calls.find((c) => c.key === 'director:report');
    check(kernel.result.status === 'stopped' && kernel.result.stopped_at === 'Kernel' && !kernel.phases.includes('Verify')
      && statuses(kernel.result.handoffs) === 'not_integrated' && reported && statuses(reported.ins.handoffs) === 'not_integrated',
    `now while the kernel back end runs leaves its gain not_integrated, as the report hears: ${statuses(kernel.result.handoffs)}`);
  }],
  ['stop_after: under the Workflow tool, which has no control global, a run goes as its arguments say', async () => {
    const lead = { title: 'tokenizer test fails on main', observed: '3/3 KeyError', reproduce: 'pytest test_tokenizer.py' };
    const whole = await run({ mode: 'feature', task: 't', confirm_leads: true }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
        unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
    }, { workflowTool: true });
    const sp = whole.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(whole.result.status === 'ready_for_review' && sp && sp.ins.confirm_leads === true,
      `a whole run, its lead confirmed in Spinoff: ${whole.result.status}, ${JSON.stringify(sp && sp.ins.confirm_leads)}`);
    const stopped = await run({ mode: 'feature', task: 't', stop_after: 'Verify' }, undefined, { workflowTool: true });
    check(stopped.result.status === 'stopped' && stopped.result.stopped_at === 'Verify'
      && stopped.result.next.say.startsWith('Stopped after Verify, as stop_after asked.'),
    `stop_after: ${stopped.result.status} at ${stopped.result.stopped_at}`);
    check(![...whole.lines, ...stopped.lines].some((l) => l.startsWith('[inferpilot] control:')), 'no control file, no control line');
  }],
  ['feature: a work package that never passes is rolled back', async () => {
    const r = await run({ mode: 'feature', task: 't', max_fix_rounds: 1 }, {
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', failure_summary: 'still wrong' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Implement', `status ${r.result.status}`);
    check(r.keys.filter((k) => k === 'implementer:implement').length === 2, 'max_fix_rounds + 1 attempts');
    check(r.keys.includes('implementer:rollback'), 'rollback called');
    check(!r.keys.includes('verify_engineer:verify'), 'no verification of a failed package');
  }],
  ['implement: a unit gate with checks still running is finished by one more call, which spends no fix round', async () => {
    const r = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => (n === 1
        ? { wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent',
          left_running: '', incomplete: 'DCP8 runs 4-5 not finished: driver pid 4242 writes logs/unit_WP1_driver.log', evidence: 'runs 1-3 pass' }
        : { wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', evidence: 'runs 1-5 pass' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const units = r.calls.filter((c) => c.key === 'test_engineer:unit');
    check(units.length === 3, `WP1 twice, WP2 once: ${units.length}`);
    check(units[1] && units[1].ins.commit === 'c_WP1' && String(units[1].ins.incomplete).includes('pid 4242')
      && units[1].ins.earlier_evidence === 'runs 1-3 pass', 'the second call finishes the same commit, told what is left');
    check(r.keys.filter((k) => k === 'implementer:implement').length === 2 && !r.keys.includes('implementer:rollback'),
      'no fix round and no rollback for a gate without a result');
  }],
  ['implement: a unit gate still without a result stops the package for a human: not rolled back, its commit kept', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true,
        fails_without_change: 'parent', left_running: '', incomplete: 'DCP1 never started: the GPUs were taken' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Implement', `status ${r.result.status}`);
    check(r.keys.filter((k) => k === 'test_engineer:unit').length === 2, 'one call to finish it, no more');
    check(r.keys.filter((k) => k === 'implementer:implement').length === 1, 'no fix round');
    check(!r.keys.includes('implementer:rollback'), 'nothing measured went against the change: no rollback');
    const imp = r.result.phases.find((p) => p.phase === 'Implement');
    check(imp && imp.verdict === 'incomplete' && imp.summary.includes('DCP1 never started'), `the stop says why: ${imp && imp.summary}`);
    check(r.result.attention.some((a) => a.wp === 'WP1' && a.issue.includes('c_WP1') && a.issue.includes('unverified')),
      `attention: ${JSON.stringify(r.result.attention)}`);
    const nothing = await run({ mode: 'feature', task: 't' }, {
      'test_engineer:unit': (ins, n) => (n === 1 ? { wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true,
        fails_without_change: 'parent', left_running: '', incomplete: 'run 3 still going' } : null),
    });
    check(nothing.result.stopped_at === 'Implement' && !nothing.keys.includes('implementer:rollback')
      && nothing.result.attention.some((a) => a.wp === 'WP1'), 'a finishing call that returns nothing leaves the gate without a result too');
    const failed = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true,
        fails_without_change: 'parent', left_running: '', incomplete: '', failure_summary: 'run 2 diverged' }),
    });
    check(failed.keys.includes('implementer:rollback') && failed.keys.filter((k) => k === 'test_engineer:unit').length === 1,
      'a check that failed is a failure: rolled back as before');
  }],
  ['implement: a unit call with no answer at all is finished by one more call, not a fix round or a rollback', async () => {
    const r = await run({ mode: 'feature', task: 't', agent_retries: 1, max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => (n === 1 ? null
        : { wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', evidence: 'ok' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const fin = r.calls.filter((c) => c.key === 'test_engineer:unit')[1];
    check(fin && fin.ins.commit === 'c_WP1' && String(fin.ins.incomplete).includes('returned no answer'),
      `the second call finishes the same commit, told the first gave no answer: ${fin && fin.ins.incomplete}`);
    check(!r.keys.includes('implementer:rollback') && r.keys.filter((k) => k === 'implementer:implement').length === 2, 'no fix round, no rollback');
    const none = await run({ mode: 'feature', task: 't', agent_retries: 1 }, { 'test_engineer:unit': () => null });
    check(none.result.stopped_at === 'Implement' && !none.keys.includes('implementer:rollback'), `no answer twice: held, not rolled back: ${none.result.status}`);
    const imp = none.result.phases.find((p) => p.phase === 'Implement' && p.verdict === 'incomplete');
    check(imp && imp.summary.includes('the call to finish it returned no answer'), `the stop names the missing finishing answer: ${imp && imp.summary}`);
    const lead = { title: 'warning', observed: 'x', where: 'y', evidence: 'z', reproduce: 'python -c 1' };
    const leads = await run({ mode: 'feature', task: 't', agent_retries: 1, confirm_leads: true }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
      'test_engineer:unit': () => null,
    });
    const sp = leads.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(sp && sp.ins.confirm_leads === false && (sp.ins.confirm_skipped || []).some((x) => x.includes('unit gate of WP1')),
      `no lead runs on GPUs a gate without a result may still use: ${JSON.stringify(sp && sp.ins.confirm_skipped)}`);
  }],
  ['implement: a unit answer is never asked for again blind, and one with checks not run says so with null', async () => {
    const finishing = (r) => r.calls.filter((c) => c.key === 'test_engineer:unit')[1] || { ins: {} };
    const good = (ins) => ({ wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent',
      left_running: '', incomplete: '', evidence: 'ok' });
    const unusable = await run({ mode: 'feature', task: 't', agent_retries: 2, max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => (n === 1 ? { wp: ins.work_package.id, unit_pass: false } : good(ins)),
    }, { schemaRetries: 1 });
    check(String(finishing(unusable).ins.incomplete).includes('returned no answer') && unusable.result.status === 'ready_for_review',
      `an unusable answer goes to the call that finishes the gate, not to the same prompt again: ${finishing(unusable).ins.incomplete}`);
    const thrown = await run({ mode: 'feature', task: 't', agent_retries: 2, max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => {
        if (n === 1) throw new Error('the backend died');
        return good(ins);
      },
    });
    check(String(finishing(thrown).ins.incomplete).includes('returned no answer'), 'nor is a unit call that failed retried blind');
    const silent = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => (n === 1 ? { wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true,
        fails_without_change: 'parent', failure_summary: 'the driver still runs' } : good(ins)),
    });
    check((CONTRACTS.get('test_engineer:unit') || []).includes('incomplete') && !silent.keys.includes('implementer:rollback')
      && silent.keys.filter((k) => k === 'implementer:implement').length === 2,
      'an answer without incomplete is not a failed gate: no fix round and no rollback');
    const unrun = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => (n === 1 ? { wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: null,
        fails_without_change: null, left_running: '', incomplete: 'feature off and T1 not started: driver pid 4242 writes logs/unit_WP1.log' } : good(ins)),
    });
    check(String(finishing(unrun).ins.incomplete).includes('pid 4242') && unrun.result.status === 'ready_for_review',
      `checks not run are null, and the gate reaches its finishing call as it was: ${finishing(unrun).ins.incomplete}`);
    const doc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'test_engineer.md'), 'utf8'), 'unit').replace(/\s+/g, ' ');
    check(doc.includes('stop the runs this gate started with `stop_launch.py`, as above'), 'a failed gate stops its runs before it returns');
    const hygiene = readFileSync(path.join(INFERPILOT, 'knowledge', 'env_hygiene.md'), 'utf8').replace(/\s+/g, ' ');
    check(doc.includes('The one exception is what a check you return in `incomplete` still needs, which the call that finishes the gate takes over')
      && doc.includes('This call leaves nothing running: before it returns it stops what the call before left, by the `<log>`s that call gave')
      && hygiene.includes('A role returns before that only when its answer says what still runs and where it writes, for the call that takes it '
        + 'over and stops it (`incomplete`, `roles/test_engineer.md`)'),
      'what a gate without a result leaves running is the finishing call\'s to stop, and nothing else outlives the call that started it');
    check(doc.includes('Steps 1 to 4 run only the checks that never started'), 'the finishing call runs only what is missing');
  }],
  ['implement: a check given as null with nothing in incomplete is a gate without a result, not a failed one', async () => {
    const good = (ins) => ({ wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '' });
    const open = (ins) => ({ wp: ins.work_package.id, unit_pass: true, feature_off_unchanged: null, fails_without_change: null, left_running: '', incomplete: '' });
    const units = (r) => r.calls.filter((c) => c.key === 'test_engineer:unit');
    const implements_ = (r) => r.keys.filter((k) => k === 'implementer:implement').length;
    const finished = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, { 'test_engineer:unit': (ins, n) => (n === 1 ? open(ins) : good(ins)) });
    check(finished.result.status === 'ready_for_review' && implements_(finished) === 2 && !finished.keys.includes('implementer:rollback'),
      `finished by one more call, no fix round and no rollback: ${finished.result.status}`);
    check(units(finished).length === 3 && units(finished)[1].ins.commit === 'c_WP1'
      && /the feature-off check and the check that the test can fail did not run/.test(units(finished)[1].ins.incomplete),
      `the finishing call is told which checks: ${units(finished)[1] && units(finished)[1].ins.incomplete}`);
    const one = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins, n) => (n === 1 ? { ...good(ins), fails_without_change: null } : good(ins)) });
    check(units(one)[1] && /^the check that the test can fail did not run/.test(units(one)[1].ins.incomplete),
      `only the check that is null is named: ${units(one)[1] && units(one)[1].ins.incomplete}`);
    const never = await run({ mode: 'feature', task: 't' }, { 'test_engineer:unit': open });
    check(never.result.status === 'blocked' && never.result.stopped_at === 'Implement' && units(never).length === 2
      && implements_(never) === 1 && !never.keys.includes('implementer:rollback'),
      `still null after the finishing call: the package stops, its commit kept: ${never.result.status} at ${never.result.stopped_at}`);
    check(never.result.attention.some((a) => a.wp === 'WP1' && a.issue.includes('c_WP1') && a.issue.includes('the feature-off check')),
      `attention: ${JSON.stringify(never.result.attention)}`);
    for (const [why, bad] of [['the unit test failed', { unit_pass: false }], ['the feature-off run changed', { feature_off_unchanged: false }],
      ['the test cannot fail', { fails_without_change: 'no' }]]) {
      const r = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, { 'test_engineer:unit': (ins) => ({ ...open(ins), ...bad }) });
      check(r.keys.includes('implementer:rollback') && units(r).length === 1,
        `${why}, whatever else did not run: a failure as before, rolled back with no finishing call`);
    }
    const doc = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', 'test_engineer.md'), 'utf8'), 'unit').replace(/\s+/g, ' ');
    check(doc.includes('Every answer has `incomplete`, `""` when every check has a result or one that ran has failed: a failed gate names '
      + 'nothing there, and a check it did not run stays `null`')
      && doc.includes('A gate with checks still without a result, none of those that ran having failed, returns `unit_pass` false'),
      'what the answer holds says the same as step 0: a failed gate leaves incomplete empty');
  }],
  ['kernel: a held integration whose implementer timed out has a commit not reported, which the report does not take for none', async () => {
    const implement = withKernelHandoff('decode hot path')['implementer:implement'];
    const r = await run({ mode: 'feature', task: 't', agent_timeout_ms: 100, ...CMD }, {
      'implementer:implement': async (ins) => {
        if (ins.work_package.id === 'K-K-WP1') await new Promise((resolve) => setTimeout(resolve, 400));
        return implement(ins);
      },
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(r.result.handoffs[0].status === 'integration_held' && r.result.handoffs[0].commit === '',
      `handoff ${JSON.stringify(r.result.handoffs[0])}`);
    const director = readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8').replace(/\s+/g, ' ');
    check(director.includes('An empty `commit` is one not reported, not one not made: the implementer\'s call timed out, and may have '
      + 'committed or still be running, so say that the branch is to be inspected once that call has stopped')
      && !director.includes('empty when the implementer made none'),
      'the director is told what an empty commit means');
  }],
  ['implement: a call finishing a unit gate that times out leaves the human its commit and what was still going', async () => {
    const r = await run({ mode: 'feature', task: 't', agent_timeout_ms: 100 }, {
      'test_engineer:unit': async (ins, n) => {
        if (n > 1) await new Promise((resolve) => setTimeout(resolve, 400));
        return { wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent',
          left_running: '', incomplete: 'DCP8 runs 4-5: driver pid 4242 writes logs/unit_WP1_driver.log' };
      },
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Implement' && !r.keys.includes('implementer:rollback'),
      `status ${r.result.status} at ${r.result.stopped_at}`);
    check(r.result.attention.some((a) => a.wp === 'WP1' && a.issue.includes('c_WP1') && a.issue.includes('pid 4242')),
      `attention: ${JSON.stringify(r.result.attention)}`);
  }],
  ['spinoff: no lead runs on GPUs a Verify round that stopped for time may still use', async () => {
    const lead = { title: 'warning', observed: 'x', where: 'y', evidence: 'z', reproduce: 'python -c 1' };
    for (const [why, args] of [['a limit the user gave', { agent_timeout_ms: 7200000 }], ['the limit it asked for', {}]]) {
      const r = await run({ mode: 'feature', task: 't', confirm_leads: true, ...args }, {
        'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`,
          unit_test_cmd: 'pytest -q t.py', leads: [lead] }),
        'verify_engineer:verify': () => ({ all_pass: false, failures: [], needs_min: 500 }),
      });
      const sp = r.calls.find((c) => c.key === 'issue_triager:spinoff');
      check(r.result.stopped_at === 'Verify' && sp && sp.ins.confirm_leads === false
        && (sp.ins.confirm_skipped || []).some((x) => x.includes('Verify round 0 stopped for time')),
        `${why}: ${JSON.stringify(sp && sp.ins.confirm_skipped)}`);
    }
  }],
  ['kernel: an integration whose unit gate has no result stops the run before Verify, its commit kept', async () => {
    const r = await run({ mode: 'feature', task: 't', ...CMD }, { ...withKernelHandoff('decode hot path'),
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: ins.work_package.id !== 'K-K-WP1', feature_off_unchanged: true,
        fails_without_change: 'parent', left_running: '', incomplete: ins.work_package.id === 'K-K-WP1' ? 'the kernel suite still runs' : '' }) });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('verify_engineer:verify') && !r.keys.includes('implementer:rollback'), 'no Verify of an unverified kernel, and no rollback');
    check(r.result.handoffs[0].status === 'integration_held' && r.result.handoffs[0].commit === 'c_K-K-WP1',
      `handoff ${JSON.stringify(r.result.handoffs[0])}`);
  }],
  ['kernel: the hand-offs after one whose integration is held are recorded, not left without a status', async () => {
    const plan = { 'architect:perf_plan': () => ({ work_packages: [], handoffs: [
      { id: 'O2', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O2/op_spec.md` },
      { id: 'O4', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O4/op_spec.md` }], perf_claim: '-6% TPOT', gate_ok: true }) };
    const r = await run({ mode: 'perf', task: 'p', ...CMD }, { ...plan,
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: ins.work_package.id !== 'K-O2', feature_off_unchanged: true,
        fails_without_change: 'parent', left_running: '', incomplete: ins.work_package.id === 'K-O2' ? 'the kernel suite still runs' : '' }) });
    const byId = Object.fromEntries(r.result.handoffs.map((h) => [h.id, h.status]));
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(byId.O2 === 'integration_held' && byId.O4 === 'recorded', `statuses ${JSON.stringify(byId)}`);
    check(r.keys.filter((k) => k === 'kernel_liaison:package').length === 1, 'the back end is not run on a hand-off after the held one');
    check(r.result.phases.some((p) => p.phase === 'Kernel' && /O4 recorded, not run/.test(p.summary)),
      `the Kernel phase says so: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Kernel'))}`);
  }],
  ['kernel: a hand-off an integration raised is recorded too when one is held, not only those the stage began with', async () => {
    const plan = { 'architect:perf_plan': () => ({ work_packages: [], handoffs: [
      { id: 'O2', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O2/op_spec.md` },
      { id: 'O4', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O4/op_spec.md` }], perf_claim: '-6% TPOT', gate_ok: true }) };
    const r = await run({ mode: 'perf', task: 'p', ...CMD }, { ...plan,
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py',
        kernel_handoff: { op_spec_path: `${RUN}/handoffs/K-${ins.work_package.id}/op_spec.md`, test_cmd: 'pytest k.py', plug_in: 'x.py:f', reason: 'hot op' } }),
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: ins.work_package.id !== 'K-O4', feature_off_unchanged: true,
        fails_without_change: 'parent', left_running: '', incomplete: ins.work_package.id === 'K-O4' ? 'the kernel suite still runs' : '' }) });
    const byId = Object.fromEntries(r.result.handoffs.map((h) => [h.id, h.status]));
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Kernel', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(byId.O2 === 'integrated' && byId.O4 === 'integration_held', `statuses ${JSON.stringify(byId)}`);
    check(byId['K-K-O2'] === 'recorded' && byId['K-K-O4'] === 'recorded',
      `the one an earlier integration raised and the held one's own: ${JSON.stringify(byId)}`);
    check(r.result.handoffs.every((h) => h.status), `none is left without a status: ${JSON.stringify(byId)}`);
    check(r.keys.filter((k) => k === 'kernel_liaison:package').length === 2, 'the back end is not run on them');
    check(r.result.phases.some((p) => p.phase === 'Kernel' && /K-K-O2, K-K-O4 recorded, not run/.test(p.summary)),
      `the Kernel phase names them: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Kernel'))}`);
  }],
  ['kernel: an integration without a unit result stops the run also from a Verify fix, a review change or a kernel retry', async () => {
    const heldFor = (id) => (ins) => ({ wp: ins.work_package.id, unit_pass: ins.work_package.id !== id, feature_off_unchanged: true,
      fails_without_change: 'parent', left_running: '', incomplete: ins.work_package.id === id ? 'the kernel suite still runs' : '' });
    const handoffFrom = (id) => (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py',
      kernel_handoff: ins.work_package.id === id ? { op_spec_path: `${RUN}/handoffs/K-${id}/op_spec.md`, test_cmd: 'pytest k.py', plug_in: 'x.py:f', reason: 'hot op' } : null });
    const verifies = (r) => r.keys.filter((k) => k === 'verify_engineer:verify').length;
    const fix = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': handoffFrom('FIX1'),
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2' }] }),
      'test_engineer:unit': heldFor('K-K-FIX1'),
    });
    check(fix.result.status === 'blocked' && verifies(fix) === 1 && !fix.keys.includes('implementer:rollback')
      && fix.result.handoffs[0].status === 'integration_held', `a Verify fix's kernel: Verify ran ${verifies(fix)} time(s), ${JSON.stringify(fix.result.handoffs)}`);
    check(fix.result.stopped_at === 'Kernel' && fix.result.next.say.includes(' at Kernel'),
      `a Verify fix's kernel stops the run at Kernel: ${fix.result.stopped_at}; ${fix.result.next.say}`);
    const review = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': handoffFrom('RV1'),
      'reviewer:review': (ins, n) => (n === 1
        ? { verdict: 'changes_requested', findings: [{ severity: 'major', where: 'x.py:1', issue: 'slow' }], work_packages: [WP('RV1')], review_path: `${RUN}/review.md` }
        : { verdict: 'approve', findings: [], review_path: `${RUN}/review.md` }),
      'test_engineer:unit': heldFor('K-K-RV1'),
    });
    check(review.result.status === 'blocked' && review.result.stopped_at === 'Kernel' && verifies(review) === 1,
      `a review change's kernel: ${review.result.status} at ${review.result.stopped_at}, Verify ran ${verifies(review)} time(s)`);
    const afterReview = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': handoffFrom('FIX1'),
      'reviewer:review': () => ({ verdict: 'changes_requested', findings: [{ severity: 'major', where: 'x.py:1', issue: 'slow' }],
        work_packages: [WP('RV1')], review_path: `${RUN}/review.md` }),
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: true, failures: [] } : { all_pass: false, failures: [{ gate: 'G2' }] }),
      'test_engineer:unit': heldFor('K-K-FIX1'),
    });
    check(afterReview.result.status === 'blocked' && afterReview.result.stopped_at === 'Kernel' && verifies(afterReview) === 2,
      `the kernel of a Verify fix after a review change: ${afterReview.result.status} at ${afterReview.result.stopped_at}, Verify ran ${verifies(afterReview)} time(s)`);
    let kernelGates = 0;
    let kernelCommits = 0;
    const implement = withKernelHandoff('decode hot path')['implementer:implement'];
    const retry = await run({ mode: 'feature', task: 't', ...CMD }, {
      'implementer:implement': (ins) => ({ ...implement(ins),
        ...(ins.work_package.id === 'K-K-WP1' && ++kernelCommits > 1 ? { commit: 'c_K-K-WP1_retry' } : {}) }),
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G3' }] }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'G3 needle' }),
      'test_engineer:unit': (ins) => heldFor(ins.work_package.id === 'K-K-WP1' && ++kernelGates > 1 ? 'K-K-WP1' : '')(ins),
    });
    check(retry.result.status === 'blocked' && verifies(retry) === 1 && retry.result.handoffs[0].status === 'integration_held'
      && retry.keys.filter((k) => k === 'implementer:rollback').length === 1,
      `a kernel handed back: Verify ran ${verifies(retry)} time(s), ${JSON.stringify(retry.result.handoffs[0])}`);
    check(retry.result.handoffs[0].commit === 'c_K-K-WP1_retry',
      `the held hand-off names the commit left on the branch, not the reverted one: ${retry.result.handoffs[0].commit}`);
    check(retry.result.stopped_at === 'Kernel', `a kernel handed back stops the run at Kernel: ${retry.result.stopped_at}`);
  }],
  ['feature: baseline that does not reproduce blocks at Setup', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'fail', baseline: 'spread 9% > 2%', gpu_ids: '0' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Setup', `status ${r.result.status}`);
    check(r.keys.includes('director:report'), 'blocked runs still get a report');
  }],
  ['setup: a skipped baseline is enough only where none is required', async () => {
    const skip = { 'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'skip', baseline: 'not needed yet', gpu_ids: '0',
      server_script: `${RUN}/scripts/server.sh`, accuracy_script: `${RUN}/scripts/accuracy.sh` }) };
    const feature = await run({ mode: 'feature', task: 't' }, skip);
    check(feature.result.status === 'blocked' && feature.result.stopped_at === 'Setup', `feature with skip: ${feature.result.status}`);
    const issue = await run({ mode: 'issue', task: 'i' }, skip);
    check(issue.result.status === 'ready_for_review', `issue with skip: ${issue.result.status}`);
    // A ci task on the newest image of its lane whose worktree rejects a package of that image is not stopped at
    // Setup: the baseline is skipped, and the guardian is given what was rejected, to make the lane's own
    // environment before it judges main. No other task goes on from such a Setup, whatever baseline it
    // reports: an issue's reproduction would not run in that image, and would read as a problem that is gone.
    const rejected = 'aiter 0.1.7 (the image\'s): ImportError: cannot import name fused_moe_v2, from python/sglang/srt/layers/moe.py';
    const rejecting = { 'director:setup': () => ({ ...skip['director:setup'](), import_rejected: rejected }) };
    const ciGoes = await run({ mode: 'ci', task: 'c' }, rejecting);
    const classify = ciGoes.calls.find((c) => c.key === 'ci_guardian:classify');
    const setupNote = ciGoes.result.phases.find((p) => p.phase === 'Setup' && p.verdict === 'pass');
    check(classify && classify.ins.import_rejected === rejected && setupNote && setupNote.summary.includes(rejected),
      `a ci task goes on to Classify with what its worktree rejects of the image, and the record has it: ${
        JSON.stringify([classify && classify.ins.import_rejected, setupNote && setupNote.summary])}`);
    // The result keeps the rejection whole, and the Setup line names it before the baseline and the notes: a line
    // keeps 600 characters, and a long baseline or note would cut it off at the end.
    const wordy = { 'director:setup': () => ({ ...rejecting['director:setup'](), baseline: 'b'.repeat(400), notes: 'n'.repeat(400),
      import_rejected: `${rejected}; ${'traceback '.repeat(80)}END` }) };
    const long = await run({ mode: 'ci', task: 'c' }, wordy);
    const longNote = long.result.phases.find((p) => p.phase === 'Setup' && p.verdict === 'pass');
    const kept = String(long.result.import_rejected || '');
    check(kept.endsWith('END') && kept.length > 600 && longNote.summary.includes(rejected) && ciGoes.result.import_rejected === rejected,
      `the result keeps the rejection whole, and the Setup line names it first: ${kept.length} characters, ${
        longNote.summary.slice(0, 90)}`);
    // The result has it also where Setup stops on something else: the rejection is still the diagnosis.
    const noScript = await run({ mode: 'ci', task: 'c' }, { 'director:setup': () => ({ ...rejecting['director:setup'](), accuracy_script: '' }) });
    check(noScript.result.status === 'blocked' && noScript.result.stopped_at === 'Setup' && noScript.result.import_rejected === rejected
      && /no accuracy script/.test(JSON.stringify(noScript.result.phases)),
      `a Setup that stops for want of a script still keeps what the worktree rejects: ${noScript.result.status} at ${
        noScript.result.stopped_at}, ${JSON.stringify(noScript.result.import_rejected)}`);
    const plainRun = await run({ mode: 'ci', task: 'c' }, skip);
    const plain = plainRun.calls.find((c) => c.key === 'ci_guardian:classify');
    check(plain && !('import_rejected' in plain.ins) && !('import_rejected' in plainRun.result),
      'a Setup that names no rejected package gives Classify none, and the result has none');
    const afterSetup = ['issue_triager:triage', 'analyst:recon', 'director:spec', 'architect:perf_plan'];
    for (const mode of ['issue', 'feature', 'perf']) {
      const stops = await run({ mode, task: 't' }, { 'director:setup': () => ({ ...rejecting['director:setup'](),
        baseline_status: mode === 'issue' ? 'skip' : 'pass' }) });
      check(stops.result.status === 'blocked' && stops.result.stopped_at === 'Setup' && !stops.keys.some((k) => afterSetup.includes(k))
        && JSON.stringify(stops.result.phases).includes(`the newest image does not run the worktree: ${rejected}`)
        && stops.result.import_rejected === rejected,
        `${mode}: no other task goes on from a Setup whose worktree rejects a package of the newest image: ${
          stops.result.status} at ${stops.result.stopped_at}, calls ${stops.keys.join(' ')}`);
    }
    const prose = await run({ mode: 'issue', task: 'i' }, { 'director:setup': () => ({ run_dir: RUN, baseline: 'PASS - 3/3' }) });
    check(prose.result.status === 'blocked' && prose.result.stopped_at === 'Setup', 'a baseline in prose without baseline_status is rejected');
  }],
  ['arguments: an issue or a ci task that can reach a fix names the model G2 measures it on; one that stops before the fix needs none', async () => {
    check(asks(await run({ mode: 'issue', task: 'i', model_path: '' }), 'model_path'), 'an issue without a model asked');
    check(asks(await run({ mode: 'ci', task: 'c', model_path: '' }), 'model_path'), 'a ci task without a model asked');
    check(asks(await run({ mode: 'issue', task: 'i', model_path: '', stop_after: 'Implement' }), 'model_path'),
      'a run that stops after Implement has a fix: asked');
    for (const [mode, stop] of [['issue', 'Triage'], ['issue', 'Reproduce'], ['issue', 'Diagnose'], ['ci', 'Classify'], ['ci', 'Bisect']]) {
      const r = await run({ mode, task: 't', model_path: '', stop_after: stop });
      check(r.result.status === 'stopped' && r.result.stopped_at === stop && !r.keys.includes('intake:define'),
        `${mode} stopping after ${stop} has no fix to measure and starts without a model: ${r.result.status} at ${r.result.stopped_at}`);
    }
    const bare = { 'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'skip', baseline: 'not needed yet', gpu_ids: '0' }) };
    const noAccuracy = await run({ mode: 'ci', task: 'c' }, bare);
    check(noAccuracy.result.status === 'blocked' && noAccuracy.result.stopped_at === 'Setup'
      && /no accuracy script/.test(JSON.stringify(noAccuracy.result.phases)),
      `a fix that G2 will measure needs the accuracy script from Setup on: ${noAccuracy.result.status} at ${noAccuracy.result.stopped_at}`);
    const early = await run({ mode: 'ci', task: 'c', model_path: '', stop_after: 'Classify' }, bare);
    check(early.result.status === 'stopped' && early.result.stopped_at === 'Classify', `a run with no fix needs none: ${early.result.status}`);
    const noServer = await run({ mode: 'issue', task: 'i' }, { 'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'skip',
      gpu_ids: '0', accuracy_script: `${RUN}/scripts/accuracy.sh` }) });
    check(noServer.result.status === 'blocked' && noServer.result.stopped_at === 'Setup'
      && /no server script/.test(JSON.stringify(noServer.result.phases)),
      `and the server script G2 serves it with: ${noServer.result.status} at ${noServer.result.stopped_at}`);
    for (const mode of ['issue', 'ci']) {
      const ve = (await run({ mode, task: 't' })).calls.find((c) => c.key === 'verify_engineer:verify');
      check(ve && ve.ins.model_path === '/models/m' && ve.ins.accuracy_script === `${RUN}/scripts/accuracy.sh`
        && ve.ins.server_script === `${RUN}/scripts/server.sh`,
        `${mode}: the model, the server script and the accuracy script reach the verify engineer, who measures the fix`);
    }
  }],
  ['stop_after: no fix of an issue or a ci task starts without a model, also when the stop before it was on a phase the route skips or the control file lifted it', async () => {
    const existing = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872'],
      triage_path: `${RUN}/t.md` }) };
    const skipped = await run({ mode: 'issue', task: 'i', model_path: '', stop_after: 'Diagnose' }, existing);
    check(skipped.result.status === 'stopped' && skipped.result.stopped_at === 'Reproduce' && !skipped.keys.includes('implementer:implement'),
      `an existing fix has no Diagnose: a stop named for it holds before the fix is applied (${skipped.result.status} at ${skipped.result.stopped_at})`);
    const applied = await run({ mode: 'issue', task: 'i', stop_after: 'Verify', apply_prs: ['#40872'] }, existing);
    check(applied.result.status === 'stopped' && applied.result.stopped_at === 'Verify' && applied.keys.includes('implementer:implement'),
      `with a model and a later stop, the existing fix is applied as before: ${applied.result.status} at ${applied.result.stopped_at}`);
    const asked = (r) => (((r.result.next || {}).ask || [])[0] || {}).field === 'model_path'
      && 'model_path' in ((((r.result.next || {}).rerun_with || {}).answers) || {});
    let reproduced = false;
    const issue = await run({ mode: 'issue', task: 'i', model_path: '', stop_after: 'Diagnose' }, {
      'issue_triager:reproduce': () => {
        reproduced = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'segfault 3/3' };
      },
    }, { control: () => (reproduced ? { stop_after: '' } : {}) });
    check(issue.result.status === 'needs_input' && issue.result.stopped_at === 'Diagnose' && asked(issue)
      && !issue.keys.includes('implementer:implement') && issue.keys.includes('director:report'),
      `issue: a stop the control file lifts starts no fix without a model; the run asks for it and reports: ${issue.result.status} at ${issue.result.stopped_at}`);
    let classified = false;
    const ci = await run({ mode: 'ci', task: 'c', model_path: '', stop_after: 'Bisect' }, {
      'ci_guardian:classify': () => {
        classified = true;
        return { failure_class: 'code_regression', failing_test_cmd: 'pytest test_x.py', window: 'a..b', evidence: 'new regression', triage_path: `${RUN}/ci_triage.md` };
      },
    }, { control: () => (classified ? { stop_after: '' } : {}) });
    check(ci.result.status === 'needs_input' && ci.result.stopped_at === 'Bisect' && asked(ci) && !ci.keys.includes('implementer:implement'),
      `ci: the same, after Bisect: ${ci.result.status} at ${ci.result.stopped_at}`);
    // The control file's last word on the stop goes with the rerun the result offers. Started with a stop before
    // the fix, and asked for the model once that stop was lifted, the task is not run again only to stop there.
    check(issue.result.next.rerun_with.stop_after === '' && ci.result.next.rerun_with.stop_after === '',
      `the rerun carries the stop as the control file left it: ${JSON.stringify([issue.result.next.rerun_with, ci.result.next.rerun_with])}`);
    // The runner's merge (runtime/run.mjs): the arguments, rerun_with over them, the answers merged, and the user's answer.
    const first = { mode: 'issue', task: 'i', model_path: '', stop_after: 'Diagnose' };
    const again = (r) => ({ ...first, ...r.result.next.rerun_with, answers: { ...r.result.next.rerun_with.answers, model_path: '/models/m' } });
    const goesOn = await run(again(issue));
    check(goesOn.result.status === 'ready_for_review' && goesOn.keys.includes('implementer:implement'),
      `with the answer the task goes on to its fix, as the operator last asked: ${goesOn.result.status} at ${goesOn.result.stopped_at}`);
    // Moved to a later phase, the stop is that phase's for the rerun too, by the phase's own name.
    let shown = false;
    const later = await run(first, {
      'issue_triager:reproduce': () => {
        shown = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'segfault 3/3' };
      },
    }, { control: () => (shown ? { stop_after: ' verify ' } : {}) });
    check(later.result.status === 'needs_input' && asked(later) && later.result.next.rerun_with.stop_after === 'Verify',
      `a stop the control file moved to Verify goes with the rerun: ${JSON.stringify(later.result.next.rerun_with)}`);
    const stopsLater = await run(again(later));
    check(stopsLater.result.status === 'stopped' && stopsLater.result.stopped_at === 'Verify',
      `and the rerun stops there: ${stopsLater.result.status} at ${stopsLater.result.stopped_at}`);
    // A stop nobody moved is the task's own, and stays in its arguments: the result names none.
    for (const control of [undefined, { control: () => ({ stop_after: 'Verify' }) }, { control: () => ({}) }]) {
      const unmoved = await run({ mode: 'feature', task: 't', stop_after: 'Verify' }, {
        'director:spec': () => ({ ...DEFAULTS['director:spec'](), workload_gap: 'the source measures agentic sessions', fallback_client: 'template' }),
      }, control);
      check(unmoved.result.status === 'needs_input' && unmoved.result.stopped_at === 'Spec' && !('stop_after' in unmoved.result.next.rerun_with),
        `a result after a stop that did not move names none (${control ? JSON.stringify(control.control()) : 'no control file'}): ${
          unmoved.result.status} at ${unmoved.result.stopped_at}, ${JSON.stringify(unmoved.result.next.rerun_with)}`);
    }
    // The file is read once more when the run ends: one that ends inside a phase passed no boundary since the
    // operator last wrote to it. Spec asks for another client after the stop was cleared while it ran.
    let atSpec = false;
    const midPhase = await run({ mode: 'feature', task: 't', stop_after: 'Verify' }, {
      'director:spec': () => {
        atSpec = true;
        return { ...DEFAULTS['director:spec'](), workload_gap: 'the source measures agentic sessions', fallback_client: 'template' };
      },
    }, { control: () => (atSpec ? { stop_after: '' } : {}) });
    check(midPhase.result.status === 'needs_input' && midPhase.result.stopped_at === 'Spec' && midPhase.result.next.rerun_with.stop_after === '',
      `a stop cleared while the last phase ran goes with the rerun: ${midPhase.result.status} at ${midPhase.result.stopped_at}, ${
        JSON.stringify(midPhase.result.next.rerun_with)}`);
    // So does the result that is written where it arises: Setup asks whether to run on an image that is not the
    // newest, after the stop was cleared while it ran.
    let atSetup = false;
    const imageAsked = await run({ mode: 'issue', task: 'i', stop_after: 'Diagnose' }, {
      'director:setup': () => {
        atSetup = true;
        return { lock: 'skipped', run_dir: '', baseline_status: 'skip', gpu_ids: '',
          image: { current: 'rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261105', wanted: 'rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261109', verdict: 'older' } };
      },
    }, { control: () => (atSetup ? { stop_after: '' } : {}) });
    const imageRerun = imageAsked.result.next.rerun_with || { answers: {} };
    check(imageAsked.result.status === 'needs_input' && imageAsked.result.stopped_at === 'Setup' && imageRerun.answers.image_ok === true
      && imageRerun.stop_after === '',
      `the image question hands the stop on too: ${imageAsked.result.status} at ${imageAsked.result.stopped_at}, ${JSON.stringify(imageRerun)}`);
    const imagePlain = await run({ mode: 'issue', task: 'i', stop_after: 'Diagnose' }, {
      'director:setup': () => ({ lock: 'skipped', run_dir: '', baseline_status: 'skip', gpu_ids: '',
        image: { current: 'rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261105', wanted: 'rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261109', verdict: 'older' } }) });
    check(imagePlain.result.status === 'needs_input' && !('stop_after' in imagePlain.result.next.rerun_with),
      `and names no stop where none moved: ${JSON.stringify(imagePlain.result.next.rerun_with)}`);
    // A rerun without a stop means it, wherever the stop came from. One an earlier answer named is cleared in the
    // answers the runner merges, and one the request's words name is not read back by the Intake over the empty field.
    let seen = false;
    const answeredStop = { mode: 'issue', task: 'i', model_path: '', answers: { stop_after: 'Diagnose' } };
    const fromAnswer = await run(answeredStop, {
      'issue_triager:reproduce': () => {
        seen = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'segfault 3/3' };
      },
    }, { control: () => (seen ? { stop_after: '' } : {}) });
    const handed = fromAnswer.result.next.rerun_with || { answers: {} };
    check(fromAnswer.result.status === 'needs_input' && asked(fromAnswer) && handed.stop_after === '' && handed.answers.stop_after === null,
      `a lifted stop that an answer had named is cleared in the answers too: ${JSON.stringify(handed)}`);
    const afterAnswer = await run({ ...answeredStop, ...handed, answers: { ...answeredStop.answers, ...handed.answers, model_path: '/models/m' } });
    check(afterAnswer.result.status === 'ready_for_review', `and the rerun goes on to its fix: ${afterAnswer.result.status} at ${afterAnswer.result.stopped_at}`);
    const reads = { 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read', task_def: { ...ins.given, stop_after: 'Diagnose' } }) };
    const worded = { mode: 'issue', task: 'i', request: 'the issue, and stop after the diagnosis' };
    const stopsAsRead = await run(worded, reads);
    const overruled = await run({ ...worded, stop_after: '' }, reads);
    const intakeIns = (overruled.calls.find((c) => c.key === 'intake:define') || { ins: { given: {} } }).ins;
    check(stopsAsRead.result.status === 'stopped' && stopsAsRead.result.stopped_at === 'Diagnose'
      && overruled.result.status === 'ready_for_review' && intakeIns.given.stop_after === '',
      `a stop the request's words name does not come back over a stop the caller cleared: ${stopsAsRead.result.status} at ${
        stopsAsRead.result.stopped_at}, then ${overruled.result.status} at ${overruled.result.stopped_at}, the Intake given ${
        JSON.stringify(intakeIns.given.stop_after)}`);
    // Answers given as a JSON string are carried in that patch whole. The runner merges it over the answers as the
    // caller gave them, and can only spread an object: the model answered before would be lost with the stop.
    let shown2 = false;
    const stringly = { mode: 'issue', task: 'i', model_path: '', client_script: '',
      answers: JSON.stringify({ stop_after: 'Diagnose', model_path: '/models/m' }) };
    const fromString = await run(stringly, {
      'issue_triager:reproduce': () => {
        shown2 = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'segfault 3/3' };
      },
    }, { control: () => (shown2 ? { stop_after: '' } : {}) });
    const patch = (fromString.result.next.rerun_with || {}).answers || {};
    check(fromString.result.status === 'needs_input' && patch.stop_after === null && patch.model_path === '/models/m' && patch.client_script === null,
      `answers given as a string are carried in the patch that clears the stop: ${JSON.stringify(fromString.result.next.rerun_with)}`);
    // The runner's merge, as runtime/run.mjs does it: the string is spread, and the patch goes over it.
    const merged2 = { ...stringly, ...fromString.result.next.rerun_with, answers: { ...stringly.answers, ...patch, client_script: '/s/client.sh' } };
    const afterString = await run(merged2);
    check(afterString.result.status === 'ready_for_review' && afterString.result.task_def.model_path === '/models/m',
      `and the rerun still has the model answered before: ${afterString.result.status} at ${afterString.result.stopped_at}, ${
        afterString.result.task_def.model_path}`);
    // The Intake's own questions come before anything of the run exists, and their rerun hands the stop on too:
    // moved while the Intake worked, it is not the one the task started with. Not where the Intake asks about the
    // stop itself, and not where nothing moved.
    let defining = false;
    const intakeAsks = (field) => ({ 'intake:define': (ins) => {
      defining = true;
      return { status: 'needs_input', summary: 'one thing is missing', task_def: { ...ins.given },
        questions: [{ field, question: `What is ${field}?`, why: 'the task does not say' }] };
    } });
    const early = { mode: 'issue', task: 'i', request: 'the issue', stop_after: 'Diagnose' };
    const atIntake = await run(early, intakeAsks('goal'), { control: () => (defining ? { stop_after: '' } : {}) });
    check(atIntake.result.status === 'needs_input' && atIntake.result.stopped_at === 'Intake' && atIntake.result.next.rerun_with.stop_after === ''
      && atIntake.result.next.rerun_with.answers.goal === null,
      `a stop cleared while the Intake worked goes with the rerun of its questions: ${JSON.stringify(atIntake.result.next.rerun_with)}`);
    defining = false;
    const movedAtIntake = await run(early, intakeAsks('goal'), { control: () => (defining ? { stop_after: 'Verify' } : {}) });
    const sameAtIntake = await run(early, intakeAsks('goal'), { control: () => ({ stop_after: 'diagnose' }) });
    const plainAtIntake = await run(early, intakeAsks('goal'));
    check(movedAtIntake.result.next.rerun_with.stop_after === 'Verify' && !('stop_after' in sameAtIntake.result.next.rerun_with)
      && !('stop_after' in plainAtIntake.result.next.rerun_with),
      `moved to another phase it is that phase, and where nothing moved the rerun names none: ${JSON.stringify([
        movedAtIntake.result.next.rerun_with, sameAtIntake.result.next.rerun_with, plainAtIntake.result.next.rerun_with])}`);
    // The stop in effect is the one that counts, wherever it came from: one an earlier answer named, or one the
    // Intake read in the request, is as obsolete once the operator has cleared it as one given as a field.
    defining = false;
    const answeredEarly = { mode: 'issue', task: 'i', request: 'the issue', answers: { stop_after: 'Diagnose' } };
    const clearedAnswer = await run(answeredEarly, intakeAsks('goal'), { control: () => (defining ? { stop_after: '' } : {}) });
    defining = false;
    const readsStop = { 'intake:define': (ins) => {
      defining = true;
      return { status: 'needs_input', summary: 'one thing is missing', task_def: { ...ins.given, stop_after: 'Diagnose' },
        questions: [{ field: 'goal', question: 'What is goal?', why: 'the task does not say' }] };
    } };
    const clearedWords = await run({ mode: 'issue', task: 'i', request: 'the issue, and stop after the diagnosis' }, readsStop,
      { control: () => (defining ? { stop_after: '' } : {}) });
    const unclearedWords = await run({ mode: 'issue', task: 'i', request: 'the issue, and stop after the diagnosis' }, readsStop);
    check(clearedAnswer.result.next.rerun_with.stop_after === '' && clearedAnswer.result.next.rerun_with.answers.stop_after === null
      && clearedWords.result.next.rerun_with.stop_after === '' && !('stop_after' in unclearedWords.result.next.rerun_with),
      `a stop that an answer or the request's words gave, cleared while the Intake worked, is cleared in the rerun: ${JSON.stringify([
        clearedAnswer.result.next.rerun_with, clearedWords.result.next.rerun_with, unclearedWords.result.next.rerun_with])}`);
    defining = false;
    const aboutStop = await run(early, intakeAsks('stop_after'), { control: () => (defining ? { stop_after: 'Verify' } : {}) });
    check(aboutStop.result.status === 'needs_input' && aboutStop.result.next.rerun_with.stop_after === ''
      && aboutStop.result.next.rerun_with.answers.stop_after === null,
      `a question about the stop itself is left to its answer: ${JSON.stringify(aboutStop.result.next.rerun_with)}`);
    // The rerun after a model mismatch carries the task's definition, its stop with it. That is the task's own
    // stop and no stop of the result's: the control file's last word goes over it, as it goes over the arguments.
    const elsewhere = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'wrong result', action: 'reproduce',
      model_mismatch: 'DeepSeek-V4.1, --tp-size 8', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) };
    const misTask = { mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', stop_after: 'Reproduce' };
    const misKept = await run(misTask, elsewhere);
    const misLifted = await run(misTask, elsewhere, { control: () => ({ stop_after: '' }) });
    const misMoved = await run(misTask, elsewhere, { control: () => ({ stop_after: 'Verify' }) });
    check(misKept.result.status === 'needs_input' && misKept.result.stopped_at === 'Triage' && misKept.result.next.rerun_with.stop_after === 'Reproduce'
      && misLifted.result.next.rerun_with.stop_after === '' && misMoved.result.next.rerun_with.stop_after === 'Verify',
      `the rerun after a mismatch stops where the control file last said, and where the task said when it said nothing: ${JSON.stringify([
        misKept.result.next.rerun_with.stop_after, misLifted.result.next.rerun_with.stop_after, misMoved.result.next.rerun_with.stop_after])}`);
    // An answer still wins over the empty field: that is how a stop the run asked about makes room for one.
    const answeredAgain = await run({ ...worded, stop_after: '', answers: { stop_after: 'Reproduce' } }, reads);
    check(answeredAgain.result.status === 'stopped' && answeredAgain.result.stopped_at === 'Reproduce',
      `an answer for the stop wins over the cleared field: ${answeredAgain.result.status} at ${answeredAgain.result.stopped_at}`);
    // A result that names a stop of its own keeps it. A run the control file stopped says to run again without
    // a stop: the stop it moved to is where the run ended, and is not handed to the rerun to end there again.
    const halted = await run({ mode: 'issue', task: 'i' }, undefined, { control: () => ({ stop_after: 'Reproduce' }) });
    check(halted.result.status === 'stopped' && halted.result.stopped_at === 'Reproduce' && halted.result.next.rerun_with.stop_after === '',
      `a run the control file stopped offers a rerun without that stop: ${halted.result.status} at ${halted.result.stopped_at}, ${
        JSON.stringify(halted.result.next.rerun_with)}`);
  }],
  ['arguments: an issue or a ci task that can reach a fix names the client G5 measures it on; one that stops before the fix needs none', async () => {
    const fields = (r) => (r.result.questions || []).map((q) => q.field);
    for (const [mode, task] of [['issue', 'i'], ['ci', 'c']]) {
      const none = await run({ mode, task, client_script: '' });
      const q = (none.result.questions || []).find((x) => x.field === 'client_script') || {};
      check(asks(none, 'client_script') && eqList(fields(none), ['client_script']), `${mode}: without a client it is asked for, and nothing else is: ${fields(none)}`);
      check(/G5 measures the fix on/.test(q.question || '') && /no slower/.test(q.why || '') && !(q.options || []).length
        && !/template/i.test(q.question || ''), `${mode}: the question says what the client is for, and offers no template: ${JSON.stringify(q)}`);
      const both = await run({ mode, task, client_script: '', model_path: '' });
      check(eqList(fields(both).sort(), ['client_script', 'model_path']), `${mode}: a task with neither is asked for the model and the client: ${fields(both)}`);
    }
    check(asks(await run({ mode: 'issue', task: 'i', client_script: '', stop_after: 'Implement' }), 'client_script'),
      'a run that stops after Implement has a fix: asked');
    for (const [mode, stop] of [['issue', 'Triage'], ['issue', 'Reproduce'], ['issue', 'Diagnose'], ['ci', 'Classify'], ['ci', 'Bisect']]) {
      const r = await run({ mode, task: 't', client_script: '', stop_after: stop });
      check(r.result.status === 'stopped' && r.result.stopped_at === stop && !r.keys.includes('intake:define'),
        `${mode} stopping after ${stop} has no fix to measure and starts without a client: ${r.result.status} at ${r.result.stopped_at}`);
    }
    // InferPilot's client, named by the task all the same, runs the task's workload: G5 never judges a fix on lengths
    // and a concurrency of the template's own.
    const tpl = await run({ mode: 'ci', task: 'c', client_script: 'template' });
    check(asks(tpl, 'workload') && eqList(fields(tpl), ['workload']), `the template named without a workload: the workload is asked for: ${fields(tpl)}`);
    const part = await run({ mode: 'issue', task: 'i', client_script: 'template', workload: '{"conc":64}' });
    check(asks(part, 'workload') && /gives no input length and no output length/.test(JSON.stringify(part.result.questions)),
      `a workload that names a part of the load is asked for again: ${JSON.stringify(part.result.questions)}`);
    const rendered = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }) };
    const load = await run({ mode: 'ci', task: 'c', client_script: 'template', workload: '{"isl":8192,"osl":1024,"conc":64}' }, rendered);
    const pe = load.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(load.result.status === 'ready_for_review' && pe && pe.ins.client_script === `${RUN}/scripts/perf.sh`,
      `with its workload the run starts, and the fix is measured on the rendered client: ${load.result.status} ${pe && pe.ins.client_script}`);
    for (const mode of ['issue', 'ci']) {
      const measured = (await run({ mode, task: 't' })).calls.find((c) => c.key === 'perf_engineer:perf_eval');
      check(measured && measured.ins.client_script === '/s/client.sh' && measured.ins.server_script === `${RUN}/scripts/server.sh`,
        `${mode}: the task's client and the run's server script reach the performance engineer, who measures the fix`);
    }
  }],
  ['stop_after: no fix of an issue or a ci task starts without a client either, nor on a workload InferPilot\'s client has only a part of, when the stop before it was on a phase the route skips or the control file lifted it', async () => {
    const asked = (r, want) => eqList(((r.result.next || {}).ask || []).map((q) => q.field), want)
      && want.every((f) => f in ((((r.result.next || {}).rerun_with || {}).answers) || {}));
    let reproduced = false;
    const issue = await run({ mode: 'issue', task: 'i', client_script: '', stop_after: 'Diagnose' }, {
      'issue_triager:reproduce': () => {
        reproduced = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'segfault 3/3' };
      },
    }, { control: () => (reproduced ? { stop_after: '' } : {}) });
    check(issue.result.status === 'needs_input' && issue.result.stopped_at === 'Diagnose' && asked(issue, ['client_script'])
      && !issue.keys.includes('implementer:implement') && issue.keys.includes('director:report'),
      `issue: a stop the control file lifts starts no fix without a client; the run asks for it and reports: ${issue.result.status} at ${issue.result.stopped_at}`);
    check(/Give the client, and run the task again/.test(issue.result.next.say) && /G5 on the task's client/.test(issue.result.next.say),
      `and says what to give, and why: ${issue.result.next.say}`);
    let classified = false;
    const ci = await run({ mode: 'ci', task: 'c', client_script: '', model_path: '', stop_after: 'Bisect' }, {
      'ci_guardian:classify': () => {
        classified = true;
        return { failure_class: 'code_regression', failing_test_cmd: 'pytest test_x.py', window: 'a..b', evidence: 'new regression', triage_path: `${RUN}/ci_triage.md` };
      },
    }, { control: () => (classified ? { stop_after: '' } : {}) });
    check(ci.result.status === 'needs_input' && ci.result.stopped_at === 'Bisect' && asked(ci, ['model_path', 'client_script'])
      && !ci.keys.includes('implementer:implement'),
      `ci: with neither, the run asks for the model and the client together: ${JSON.stringify((ci.result.next || {}).ask)}`);
    check(/Give the model and the client, and run the task again/.test(ci.result.next.say), `and says so: ${ci.result.next.say}`);
    const existing = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872'],
      triage_path: `${RUN}/t.md` }) };
    let triaged = false;
    const pr = await run({ mode: 'issue', task: 'i', client_script: '', stop_after: 'Triage', apply_prs: ['#40872'] }, {
      'issue_triager:triage': () => {
        triaged = true;
        return existing['issue_triager:triage']();
      },
    }, { control: () => (triaged ? { stop_after: '' } : {}) });
    check(pr.result.status === 'needs_input' && pr.result.stopped_at === 'Reproduce' && asked(pr, ['client_script'])
      && !pr.keys.includes('implementer:implement'),
      `an existing fix PR is not applied without a client: ${pr.result.status} at ${pr.result.stopped_at}`);
    // A task that stops before its fix is asked nothing about the workload of InferPilot's client, and Setup renders
    // the template with what the task had. Where the control file lifts the stop, the run asks for what the workload
    // leaves out before any code changes: G5 never judges a fix on lengths or a concurrency of the template's own.
    const rendered = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }) };
    const lifting = (answers) => {
      let shown = false;
      return [{ ...rendered, ...answers, 'issue_triager:reproduce': () => {
        shown = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'segfault 3/3' };
      } }, { control: () => (shown ? { stop_after: '' } : {}) }];
    };
    const partArgs = { mode: 'issue', task: 'i', client_script: 'template', workload: '{"conc":64}', stop_after: 'Diagnose' };
    const stays = await run(partArgs, rendered);
    check(stays.result.status === 'stopped' && stays.result.stopped_at === 'Diagnose',
      `a run that stops before its fix is asked nothing about the template's workload: ${stays.result.status} at ${stays.result.stopped_at}`);
    const part = await run(partArgs, ...lifting());
    const pq = ((part.result.next || {}).ask || [])[0] || {};
    check(part.result.status === 'needs_input' && part.result.stopped_at === 'Diagnose' && asked(part, ['workload'])
      && !part.keys.includes('implementer:implement') && part.keys.includes('director:report'),
      `the stop lifted, no fix starts on a workload the template has a part of: ${part.result.status} at ${part.result.stopped_at}, asks ${
        JSON.stringify(((part.result.next || {}).ask || []).map((q) => q.field))}`);
    check(/the task gives no input length and no output length for it/.test(pq.why || '') && /lengths, concurrency/.test(pq.question || ''),
      `the question says what the workload leaves out: ${JSON.stringify(pq)}`);
    const again = (part.result.next || {}).rerun_with || {};
    check(again.workload === '' && /Give the whole workload of InferPilot's client, and run the task again/.test(part.result.next.say),
      `the part the task gave is cleared for the next run, so that the answer takes its place: ${JSON.stringify(again)} | ${part.result.next.say}`);
    const whole = await run({ ...partArgs, ...again, answers: { workload: '{"isl":8192,"osl":1024,"conc":64}' } }, ...lifting());
    const pe = whole.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(whole.result.status === 'ready_for_review' && pe && JSON.stringify(pe.ins.workload) === '{"isl":8192,"osl":1024,"conc":64}'
      && pe.ins.client_script === `${RUN}/scripts/perf.sh`,
      `with the answer the fix goes on, and is measured on the whole workload: ${whole.result.status}, ${pe && JSON.stringify(pe.ins.workload)}`);
    const none = await run({ mode: 'issue', task: 'i', client_script: 'template', stop_after: 'Diagnose' }, ...lifting());
    const nq = ((none.result.next || {}).ask || [])[0] || {};
    check(none.result.status === 'needs_input' && asked(none, ['workload']) && /the task names none/.test(nq.why || '')
      && !('workload' in ((none.result.next || {}).rerun_with || {})),
      `a task that names the template and no workload at all is asked the same, with nothing to clear: ${JSON.stringify(none.result.next)}`);
    const inHarness = await run({ ...partArgs, harness: '{"ISL":8192,"OSL":1024}' }, ...lifting());
    check(inHarness.result.status === 'ready_for_review', `lengths given in harness count, as at Intake: ${inHarness.result.status}`);
    let classified2 = false;
    const ciPart = await run({ mode: 'ci', task: 'c', client_script: 'template', workload: '{"isl":8192}', model_path: '', stop_after: 'Bisect' }, {
      ...rendered,
      'ci_guardian:classify': () => {
        classified2 = true;
        return { failure_class: 'code_regression', failing_test_cmd: 'pytest test_x.py', window: 'a..b', evidence: 'new regression', triage_path: `${RUN}/ci_triage.md` };
      },
    }, { control: () => (classified2 ? { stop_after: '' } : {}) });
    check(ciPart.result.status === 'needs_input' && ciPart.result.stopped_at === 'Bisect' && asked(ciPart, ['model_path', 'workload'])
      && /Give the model and the whole workload of InferPilot's client/.test(ciPart.result.next.say),
      `ci: the same, asked together with what else the fix lacks: ${JSON.stringify((ciPart.result.next || {}).ask)} | ${ciPart.result.next.say}`);
  }],
  ['issue: the fix for a model that answers no text questions is measured by the task\'s own output comparison, which a task that names none is asked for after Setup', async () => {
    const noText = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), text_model: false }) };
    // The script is asked for, and with it whether Setup took the model for the wrong kind: either answer goes on.
    const asked = (r) => eqList(((r.result.next || {}).ask || []).map((q) => q.field), ['output_script', 'text_model'])
      && eqList(Object.keys((((r.result.next || {}).rerun_with || {}).answers) || {}), ['output_script', 'text_model']);
    const none = await run({ mode: 'issue', task: 'i' }, noText);
    const q = ((none.result.next || {}).ask || [])[0] || {};
    check(none.result.status === 'needs_input' && none.result.stopped_at === 'Setup' && asked(none)
      && !none.keys.includes('issue_triager:triage') && none.keys.includes('director:report'),
      `Setup says the model answers no text questions and the task names no script: the run asks for it before anything else runs, and reports (${
        none.result.status} at ${none.result.stopped_at}, asks ${JSON.stringify(((none.result.next || {}).ask || []).map((x) => x.field))})`);
    check(/compares the model's outputs/.test(q.question || '') && /PORT/.test(q.question || '') && /OUT_DIR/.test(q.question || '')
      && /BASE_DIR/.test(q.question || '') && /InferPilot has no template for it/.test(q.question || '') && !(q.options || []).length,
      `the question says what the script does, and offers nothing in its place: ${JSON.stringify(q)}`);
    check(/\/models\/m answers no text questions, so gsm8k cannot be put to it/.test(q.why || '') && /the same inputs and seeds on the base and on the fix/.test(q.why || '')
      && /with stop_after set to a phase before the fix, no script is needed/.test(q.why || ''), `and why it is asked: ${q.why}`);
    check(/Give the script that compares the model's outputs, or say that the model answers text questions after all \(text_model\), and run the task again/
      .test(none.result.next.say), `the result says what to give: ${none.result.next.say}`);
    // Setup judges by the model's files and the command that serves it, and can be wrong: only the user can say so
    // before a server is launched. The second question offers that word, and the word stands in Setup's place.
    const q2 = ((none.result.next || {}).ask || [])[1] || {};
    check(q2.field === 'text_model' && /^Or does the model answer text questions after all\? Say true, and no script is needed/.test(q2.question)
      && /Setup took \/models\/m for one that answers no text questions/.test(q2.why) && /the verify engineer, who launches the model, has the last word/.test(q2.why)
      && eqList(q2.options, ['true']), `the user is offered the word that corrects Setup: ${JSON.stringify(q2)}`);
    // A round on the user's word against Setup's says what the server showed and gives gsm8k's result (below): these
    // runs' rounds do.
    const gsm8kRan = { 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), text_model: true,
      gates: { G0: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q)' } }) };
    for (const [how, word] of [['an answer', { answers: { text_model: 'true' } }], ['an answer given as a boolean', { answers: { text_model: true } }],
      ['a field of the task', { text_model: true }], ['a field given as a word', { text_model: ' True ' }]]) {
      const corrected = await run({ mode: 'issue', task: 'i', ...none.result.next.rerun_with, ...word }, { ...noText, ...gsm8kRan });
      const cv = corrected.calls.find((c) => c.key === 'verify_engineer:verify');
      check(corrected.result.status === 'ready_for_review' && cv && cv.ins.text_model === true && !cv.ins.output_script
        && corrected.result.phases.some((p) => p.phase === 'Setup' && p.verdict === 'text_model'
          && /the task says that the model answers text questions \(text_model\), and Setup took it for one that answers none/.test(p.summary)),
        `said as ${how}, the user's word stands in Setup's place, and gsm8k is put to the model: ${corrected.result.status}, ${cv && cv.ins.text_model}`);
    }
    // Only what the caller gave is the user's word: what the Intake read into a request is its reading, and corrects nothing.
    const readIn = await run({ mode: 'issue', task: 'i', request: 'the issue; it is a chat model, I think' }, { ...noText,
      'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read', task_def: { ...ins.given, text_model: true } }) });
    check(readIn.result.status === 'needs_input' && readIn.result.stopped_at === 'Setup' && asked(readIn),
      `a word the Intake read into the request does not stand in Setup's place: ${readIn.result.status} at ${readIn.result.stopped_at}`);
    // Nor does it go into the run's record: from there a follow-up or a rerun would carry it as the caller's own.
    const another = [{ problem: 'the server hangs on shutdown', priority: 'P2' }];
    const withOthers = (list) => ({ 'issue_triager:triage': () => ({ priority: 'P0', category: 'crash', action: 'reproduce',
      reason: 'the crash, the more urgent of two', other_problems: list, triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) });
    const readOn = await run({ mode: 'issue', task: 'sglang#41299', request: 'the issue; it is a chat model, I think', stop_after: 'Reproduce' }, {
      ...withOthers(another),
      'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read', task_def: { ...ins.given, text_model: true } }) });
    const followed = (readOn.result.next.start || [])[0];
    check(!('text_model' in readOn.result.task_def) && followed && !('text_model' in followed.args),
      `the Intake's reading of the model is in no record and no follow-up: ${JSON.stringify([readOn.result.task_def.text_model,
        followed && followed.args.text_model])}`);
    const saidOn = await run({ mode: 'issue', task: 'sglang#41299', text_model: true, stop_after: 'Reproduce' }, withOthers(another));
    check(saidOn.result.task_def.text_model === true && ((saidOn.result.next.start || [])[0] || { args: {} }).args.text_model === true,
      `the caller's own word is kept, for the run and for a follow-up on the same model: ${JSON.stringify(saidOn.result.next.start)}`);
    // Not a word this run's Verify disproved: whoever launched the model said the opposite, and the follow-up on
    // the same model starts without the word, for Setup to say what the model is. The run's record keeps the
    // word as it was given. Either way round.
    const comparedOk = "pass: 16 images of 5d6e7f8 in RUN_DIR/outputs/fix-5d6e7f8 match the base's (output_script: PSNR >= 35 dB on each)";
    for (const [word, setupSays, verifySays, g2] of [[true, false, false, comparedOk], [false, true, true, 'pass 0.893 vs 0.895 (1319 q)']]) {
      const refuted = await run({ mode: 'issue', task: 'sglang#41299', text_model: word, output_script: '/s/outputs.sh' }, {
        ...withOthers(another), 'director:setup': () => ({ ...DEFAULTS['director:setup'](), text_model: setupSays }),
        'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), text_model: verifySays, server_code_changed: true,
          gates: { issue_repro: 'pass', G2: g2 } }) });
      const next1 = ((refuted.result.next.start || [])[0] || { args: { text_model: 'no follow-up' } }).args;
      check(refuted.result.status === 'ready_for_review' && refuted.result.task_def.text_model === word && !('text_model' in next1)
        && next1.output_script === '/s/outputs.sh',
        `a word (${word}) that Verify disproved is not handed to a follow-up, and stays in the run's record: ${refuted.result.status}, ${
          JSON.stringify([refuted.result.task_def.text_model, next1.text_model])}`);
    }
    // An Intake that takes the model for one that answers no text questions, as Setup did, asks for its output
    // comparison. Against the caller's word that it answers them, the question is not put: the run reaches Setup.
    const intakeAsks = { 'intake:define': (ins) => ({ status: 'needs_input', summary: 'a diffusion model, by its files',
      task_def: { ...ins.given, ...ins.answers },
      questions: [{ field: 'output_script', question: 'Which script compares the outputs?', why: 'the model answers no text questions' }] }) };
    const heard = await run({ mode: 'issue', task: 'i', request: 'the issue', answers: { text_model: true } }, { ...noText, ...intakeAsks, ...gsm8kRan });
    check(heard.result.status === 'ready_for_review' && heard.keys.includes('director:setup'),
      `an Intake that asks for the script against the caller's word does not stop the run: ${heard.result.status} at ${heard.result.stopped_at}`);
    const unheard = await run({ mode: 'issue', task: 'i', request: 'the issue' }, { ...noText, ...intakeAsks });
    check(unheard.result.status === 'needs_input' && unheard.result.stopped_at === 'Intake'
      && eqList((unheard.result.next.ask || []).map((x) => x.field), ['output_script']) && !unheard.keys.includes('director:setup'),
      `without that word the Intake's question is put: ${unheard.result.status} at ${unheard.result.stopped_at}`);
    const saidNone = await run({ mode: 'issue', task: 'i', request: 'the issue', answers: { text_model: false } }, { ...noText, ...intakeAsks });
    check(saidNone.result.status === 'needs_input' && saidNone.result.stopped_at === 'Intake',
      `and with the word that the model answers none: ${saidNone.result.status} at ${saidNone.result.stopped_at}`);
    // The verify engineer launches the model, and has the last word: where the user was wrong, the round passes nothing.
    const wrongWord = await run({ mode: 'issue', task: 'i', text_model: true }, { ...noText,
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), text_model: false, server_code_changed: true,
        gates: { issue_repro: 'pass', G2: 'not run: the model answers no text questions, and the task names no output_script' } }) });
    check(wrongWord.result.status === 'blocked' && wrongWord.result.stopped_at === 'Verify'
      && /Name the script \(output_script\)/.test(wrongWord.result.next.say),
      `a word the server contradicts does not get the fix past Verify: ${wrongWord.result.status} at ${wrongWord.result.stopped_at}`);
    // On the user's word alone the run asked for no output comparison. Whoever launches the model says which it
    // is: the verify engineer is told that the word is not confirmed, and a round is accepted only once one has
    // said text_model, as the server showed it, and with a G2 that ran. Left out, the fix would have neither
    // gsm8k nor a comparison behind it.
    const onWord = (answer) => run({ mode: 'issue', task: 'i', text_model: true }, { ...noText,
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true, ...answer }) });
    const scores = { issue_repro: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q)' };
    for (const [said, answer, why] of [
      ['gives gsm8k\'s scores and does not say what the model is', { gates: scores }, /accepted without saying which the server showed \(text_model\): G2 is "pass 0\.893/],
      ['says what the model is and leaves G2 out', { text_model: true, gates: { issue_repro: 'pass' } }, /accepted without gsm8k's result on it: G2 is not reported/],
      ['says what the model is and that G2 did not run', { text_model: true, gates: { issue_repro: 'pass', G2: 'not run: the fix changes one line' } },
        /accepted without gsm8k's result on it: G2 is "not run/],
      ['says what the model is and that it skipped G2', { text_model: true, gates: { issue_repro: 'pass', G2: 'skipped: 1319 questions would take too long' } },
        /accepted without gsm8k's result on it: G2 is "skipped/]]) {
      const unsaid = await onWord(answer);
      const whyNot = (unsaid.result.phases.filter((p) => p.phase === 'Verify').pop() || {}).summary || '';
      check(unsaid.result.status === 'blocked' && unsaid.result.stopped_at === 'Verify' && !unsaid.keys.includes('perf_engineer:perf_eval')
        && /the task says that the model answers text questions \(text_model\) where Setup took it for one that answers none/.test(whyNot)
        && why.test(whyNot),
        `on the user's word against Setup's, a round that ${said} is not accepted: ${unsaid.result.status} at ${unsaid.result.stopped_at}, ${whyNot}`);
    }
    // Such a round is refused like any other pass the run does not accept: one that does not say what it left
    // running is asked first, and no lead is confirmed on GPUs it may still hold.
    const wordLead = { title: 'tokenizer test fails on main', observed: '3/3 KeyError', reproduce: 'pytest test_tokenizer.py' };
    const refusedOnWord = await run({ mode: 'issue', task: 'i', text_model: true, confirm_leads: true }, { ...noText,
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true, gates: { issue_repro: 'pass' } }),
      'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after') ? null : { in_use: '' }),
      'implementer:implement': (ins) => ({ ...DEFAULTS['implementer:implement'](ins), leads: [wordLead] }) });
    const spWord = refusedOnWord.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(refusedOnWord.result.status === 'blocked' && refusedOnWord.result.stopped_at === 'Verify'
      && refusedOnWord.calls.filter((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'after 0').length === 1
      && spWord && spWord.ins.confirm_leads === false
      && (spWord.ins.confirm_skipped || []).some((x) => /Verify round 0 did not say whether what it started has stopped/.test(x)),
      `a round refused on the user's word is asked what it left running before a lead is confirmed: ${refusedOnWord.result.status} at ${
        refusedOnWord.result.stopped_at}, ${JSON.stringify(spWord && [spWord.ins.confirm_leads, spWord.ins.confirm_skipped])}`);
    // Once the verify engineer has said the same of the model, the fix is one for a text model like any other: the
    // run reads no scores out of G2's words, so a score of exactly 0 or 1, per cent, or a miss the baseline shares
    // is judged as for any fix.
    const known = { all_pass: false, failures: [{ gate: 'G2', blocking: false, summary: 'known issue KI-3' }] };
    for (const [said, g2, more] of [['a pass against the baseline', 'pass 0.893 vs 0.895 (1319 q)', {}],
      ['the score where the fix has no baseline', '0.893 (1319 q), no baseline: the base does not start on this configuration', {}],
      ['whole-number scores', 'pass 1 vs 1 (1319 q)', {}], ['a score of 0 without a baseline', '0 (1319 q), no baseline: the base does not start', {}],
      ['scores in per cent', 'pass 89.3% vs 89.5% (1319 q)', {}],
      ['a miss the baseline shares, listed as one that does not block', 'fail 0.851 vs 0.853 (1319 q), KI-3', known]]) {
      const confirmed = await onWord({ text_model: true, gates: { issue_repro: 'pass', G2: g2 }, ...more });
      check(confirmed.result.status === 'ready_for_review', `said by the verify engineer too, with ${said} the round is judged as any other: ${
        confirmed.result.status} at ${confirmed.result.stopped_at}`);
    }
    // The verify engineer is told that the word is not confirmed, until a round has said what the server showed:
    // said in a round that failed, it holds for the rounds after it.
    const twoRounds = await run({ mode: 'issue', task: 'i', text_model: true }, { ...noText,
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true, text_model: true, all_pass: false, gates: { issue_repro: 'fail' },
          failures: [{ gate: 'issue_repro', blocking: true, evidence: 'fails 3 of 3' }] }
        : { ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true, gates: scores }) });
    const told = twoRounds.calls.filter((c) => c.key === 'verify_engineer:verify').map((c) => c.ins.text_model_unconfirmed === true);
    check(twoRounds.result.status === 'ready_for_review' && eqList(told, [true, false]),
      `the verify engineer is told while the word is unconfirmed, and no longer once a round has said it: ${twoRounds.result.status}, ${told}`);
    // Setup is given the caller's word with the task, for its record of the run's inputs, and still says what it finds.
    const setupOf = (r) => (r.calls.find((c) => c.key === 'director:setup') || { ins: {} }).ins;
    const worded2 = await onWord({ text_model: true, gates: scores });
    const unworded = await run({ mode: 'issue', task: 'i' });
    check(setupOf(worded2).text_model === true && !('text_model' in setupOf(unworded)) && !('text_model_unconfirmed' in setupOf(worded2)),
      `Setup is given the caller's word, and none where the caller gave none: ${JSON.stringify([setupOf(worded2).text_model, setupOf(unworded).text_model])}`);
    // A fix that changes no code the server runs has no G2 to give, whoever said what the model is.
    const noCode = await run({ mode: 'issue', task: 'i', text_model: true }, { ...noText,
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: false,
        gates: { issue_repro: 'pass', G2: 'not run: no code the server runs changed' } }) });
    check(noCode.result.status === 'ready_for_review', `a fix to tests alone is asked for no gsm8k on that word: ${noCode.result.status}`);
    // The rule is for the word that stands against Setup's: where the two agree, a round is judged as before.
    const agreed = await run({ mode: 'issue', task: 'i', text_model: true }, {
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true, gates: { issue_repro: 'pass' } }) });
    const agreedVerify = (agreed.calls.find((c) => c.key === 'verify_engineer:verify') || { ins: {} }).ins;
    check(agreed.result.status === 'ready_for_review' && !('text_model_unconfirmed' in agreedVerify),
      `a word Setup agrees with changes nothing: ${agreed.result.status}`);
    // The word goes both ways: a model Setup took for one that answers text questions, and the user says answers none.
    const saysNone = await run({ mode: 'issue', task: 'i', text_model: false });
    check(saysNone.result.status === 'needs_input' && saysNone.result.stopped_at === 'Setup'
      && eqList((saysNone.result.next.ask || []).map((x) => x.field), ['output_script'])
      && /Give the script that compares the model's outputs, and run the task again/.test(saysNone.result.next.say),
      `the user's word that the model answers none asks for the script, and for nothing the user has already said: ${
        saysNone.result.status}, ${JSON.stringify((saysNone.result.next.ask || []).map((x) => x.field))}`);
    const saysNoneWith = await run({ mode: 'issue', task: 'i', text_model: 'false', output_script: '/s/outputs.sh' });
    const sv = saysNoneWith.calls.find((c) => c.key === 'verify_engineer:verify');
    check(sv && sv.ins.text_model === false && sv.ins.output_script === '/s/outputs.sh',
      `and with the script the verify engineer is told what the user said: ${sv && JSON.stringify([sv.ins.text_model, sv.ins.output_script])}`);
    // A value that is neither is asked about at Intake: read as nothing, it would leave Setup's word standing.
    for (const odd of ['yes', 1, 'text']) {
      const unclear = await run({ mode: 'issue', task: 'i', text_model: odd }, noText);
      check(asks(unclear, 'text_model'), `text_model ${JSON.stringify(odd)} is asked about before anything is set up: ${unclear.result.status} at ${
        unclear.result.stopped_at}`);
    }
    // A word is a boolean or a string. A list or an object that reads "true" once it is made a string is not what
    // the user said, and one that cannot be made a string at all stops nothing but the question: each is asked about.
    for (const [how, args] of [['a list as the field', { text_model: [true] }], ['a list as the answer', { answers: { text_model: ['true'] } }],
      ['an object as the field', { text_model: { toString: 'true' } }], ['an object as the answer', { answers: { text_model: { value: true } } }]]) {
      const shaped = await run({ mode: 'issue', task: 'i', ...args }, noText);
      check(asks(shaped, 'text_model') && !shaped.keys.includes('director:setup'),
        `text_model given as ${how} is asked about, and stands for no word: ${shaped.result.status} at ${shaped.result.stopped_at}`);
    }
    const given = await run({ mode: 'issue', task: 'i', ...none.result.next.rerun_with, answers: { output_script: ' /s/outputs.sh ' } }, noText);
    const ve = given.calls.find((c) => c.key === 'verify_engineer:verify');
    check(given.result.status === 'ready_for_review' && ve && ve.ins.output_script === '/s/outputs.sh' && ve.ins.text_model === false,
      `with the answer the run goes to its end, and the verify engineer reads the script and what the model is: ${given.result.status}, ${
        ve && JSON.stringify([ve.ins.output_script, ve.ins.text_model])}`);
    check(given.result.task_def.output_script === ' /s/outputs.sh ', `the definition the run records names it: ${JSON.stringify(given.result.task_def.output_script)}`);
    // A model that answers text questions is measured on gsm8k: nothing is asked, with a script or without.
    const text = await run({ mode: 'issue', task: 'i' });
    const tv = text.calls.find((c) => c.key === 'verify_engineer:verify');
    check(text.result.status === 'ready_for_review' && tv && tv.ins.text_model === true && !tv.ins.output_script,
      `a Setup that does not say counts the model as one that answers text questions, and nothing is asked: ${text.result.status}, ${tv && tv.ins.text_model}`);
    const says = await run({ mode: 'issue', task: 'i' }, { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), text_model: true }) });
    check(says.result.status === 'ready_for_review', `nor of a model Setup says answers them: ${says.result.status}`);
    // A run that stops before its fix needs no script. Where the control file lifts the stop, the run asks before any code changes.
    const early = await run({ mode: 'issue', task: 'i', stop_after: 'Diagnose' }, noText);
    check(early.result.status === 'stopped' && early.result.stopped_at === 'Diagnose',
      `a run that stops before its fix is not asked: ${early.result.status} at ${early.result.stopped_at}`);
    const atSetup = await run({ mode: 'issue', task: 'i', stop_after: 'Setup' }, noText);
    check(atSetup.result.status === 'stopped' && atSetup.result.stopped_at === 'Setup', `nor one that stops after Setup: ${atSetup.result.status}`);
    let reproduced = false;
    const lifted = await run({ mode: 'issue', task: 'i', stop_after: 'Diagnose' }, {
      ...noText,
      'issue_triager:reproduce': () => {
        reproduced = true;
        return { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'black images 3/3' };
      },
    }, { control: () => (reproduced ? { stop_after: '' } : {}) });
    check(lifted.result.status === 'needs_input' && lifted.result.stopped_at === 'Diagnose' && asked(lifted)
      && !lifted.keys.includes('implementer:implement') && lifted.keys.includes('director:report'),
      `a stop the control file lifts starts no fix without the script: ${lifted.result.status} at ${lifted.result.stopped_at}`);
    check(/G2 on the task's own output comparison, since the model answers no text questions/.test(lifted.result.next.say)
      && /Give the script that compares the model's outputs, or say that the model answers text questions after all \(text_model\), and run the task again/
        .test(lifted.result.next.say),
      `and says what the fix lacks, and why: ${lifted.result.next.say}`);
    // Setup took the model for one that answers text questions, and the round finds that it does not: no gsm8k ran, and
    // there is no script to compare outputs with. The fix has no G2, and the round passes nothing.
    const found = (changed) => ({ 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), text_model: false, server_code_changed: changed,
      gates: { issue_repro: 'pass', G2: 'not run: the model answers no text questions, and the task names no output_script' } }) });
    const late = await run({ mode: 'issue', task: 'i' }, found(true));
    const why = (late.result.phases.filter((p) => p.phase === 'Verify').pop() || {}).summary || '';
    check(late.result.status === 'blocked' && late.result.stopped_at === 'Verify' && !late.keys.includes('perf_engineer:perf_eval')
      && !late.keys.some((k) => k.startsWith('pr_engineer')),
      `a round that finds such a model without the script does not pass, whatever it reports: ${late.result.status} at ${late.result.stopped_at}`);
    check(/the model answers no text questions, and the task names no output_script/.test(why) && /Name the script \(output_script\), and run the task again/.test(why)
      && /Name the script \(output_script\)/.test(late.result.next.say), `and the result says what to do: ${why} | ${late.result.next.say}`);
    // With the script, G2 is the comparison it makes, and the round is accepted only on its result: a pass, or the
    // outputs kept where the run has no baseline. A G2 the round skipped or left out passes nothing, script or not.
    const compared = (gates, more = {}) => ({ 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), text_model: false,
      server_code_changed: true, gates: { issue_repro: 'pass', ...gates }, ...more }) });
    const scripted = { mode: 'issue', task: 'i', output_script: '/s/outputs.sh' };
    for (const g2 of ["pass: 16 images of 5d6e7f8 in RUN_DIR/outputs/fix-5d6e7f8 match the base's (output_script: PSNR >= 35 dB on each)",
      "16 images of 5d6e7f8 written to RUN_DIR/outputs/fix-5d6e7f8, no baseline: the base's are the black images the issue reports"]) {
      const withScript = await run(scripted, compared({ G2: g2 }));
      check(withScript.result.status === 'ready_for_review', `with the task's script and its result (${g2.slice(0, 24)}...) the round is accepted: ${
        withScript.result.status}`);
    }
    for (const [said, gates, more] of [
      ['says it did not run the comparison', { G2: 'not run: the fix changes one line' }, {}],
      ['leaves G2 out', {}, {}],
      ['reports a comparison that failed without blocking', { G2: 'fail: 3 of 16 images differ beyond the tolerance (KI-002)' },
        { all_pass: false, failures: [{ gate: 'G2', blocking: false, summary: 'known issue KI-002' }] }],
      // "no baseline" is the documented result and nothing looser: the outputs that were kept, and where.
      ['says it did not run for want of a baseline', { G2: 'not run: no baseline available' }, {}],
      ['reports a failure that mentions no baseline', { G2: 'fail: 3 of 16 images differ from the last good commit; no baseline on the base' },
        { all_pass: false, failures: [{ gate: 'G2', blocking: false, summary: 'no baseline on the base' }] }],
      ['says there is no baseline without the outputs it kept', { G2: 'no baseline: the base does not start on this configuration' }, {}],
      ['says it skipped the comparison, with outputs somewhere', { G2: 'skipped, no baseline; an earlier round wrote RUN_DIR/outputs/fix-5d6e7f8' }, {}],
      ['says it did not run, and names a directory', { G2: 'not run: no baseline; RUN_DIR/outputs/fix-5d6e7f8 holds an earlier round\'s outputs' }, {}],
      ['says the comparison failed, with no baseline and a directory', { G2: 'fail: no baseline, outputs in RUN_DIR/outputs/fix-5d6e7f8' }, {}],
      // A comparison among the round's failures is not excused by a known issue, whatever the gate says.
      ['calls the comparison a pass and lists it among its failures', { G2: "pass: 13 of 16 images match the base's; 3 differ, as KI-002 says" },
        { all_pass: false, failures: [{ gate: 'G2', blocking: false, summary: 'known issue KI-002' }] }],
    ]) {
      const skipped = await run(scripted, compared(gates, more));
      const said2 = (skipped.result.phases.filter((p) => p.phase === 'Verify').pop() || {}).summary || '';
      check(skipped.result.status === 'blocked' && skipped.result.stopped_at === 'Verify' && !skipped.keys.includes('perf_engineer:perf_eval')
        && !skipped.keys.some((k) => k.startsWith('pr_engineer')),
        `with the script, a round that ${said} is not accepted: ${skipped.result.status} at ${skipped.result.stopped_at}`);
      check(/accepted without the result of its output comparison: G2 is ("|not reported)/.test(said2)
        && /G2 of such a fix is the task's output_script, run on the base and on the fix/.test(said2), `and the run record says why: ${said2}`);
    }
    // A difference the comparison reports is never the baseline's to keep: where the investigator finds the same on
    // the base, the script cannot tell the fix from noise. No known issue is recorded, which would excuse every
    // later miss, and the run stops for a human after that one round.
    const noisy = await run(scripted, { ...compared({ G2: 'fail: 3 of 16 images differ beyond the tolerance' },
      { all_pass: false, failures: [{ gate: 'G2', blocking: true, evidence: 'PSNR 31 dB on 3 of 16, the script asks 35' }] }),
    'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-7', title: 'the base differs from itself' },
      summary: 'two runs of the base differ as much' }) });
    const noisyWhy = (noisy.result.phases.filter((p) => p.phase === 'Investigate').pop() || {}).summary || '';
    check(noisy.result.status === 'blocked' && noisy.result.stopped_at === 'Verify' && !(noisy.result.known_issues || []).length
      && noisy.calls.filter((c) => c.key === 'verify_engineer:verify').length === 1 && !noisy.keys.some((k) => k.startsWith('pr_engineer'))
      && /no known issue excuses a difference the comparison reports/.test(noisyWhy) && /a human decides/.test(noisyWhy),
      `a comparison that differs on the base as well stops the run for a human, with no known issue: ${noisy.result.status} at ${
        noisy.result.stopped_at}, ${JSON.stringify(noisy.result.known_issues)} | ${noisyWhy}`);
    // gsm8k on a model that answers text questions is judged as before: a failure the baseline shares is a known issue.
    const shared = await run({ mode: 'issue', task: 'i' }, {
      'verify_engineer:verify': (ins, n) => (n === 1 ? { ...DEFAULTS['verify_engineer:verify'](), all_pass: false,
        failures: [{ gate: 'G2', blocking: true, evidence: 'gsm8k 0.84 on both arms' }] } : DEFAULTS['verify_engineer:verify']()),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-8', title: 'gsm8k is low on the base too' }, summary: 'on the base too' }) });
    check(shared.result.status === 'ready_for_review' && (shared.result.known_issues || []).some((k) => k.id === 'KI-8'),
      `a text model's G2 that the baseline shares is a known issue, as before: ${shared.result.status}`);
    // The verify engineer has the server, and the last word on what the model is, either way. A model Setup took
    // for one that answers no text questions and that answers them after all is measured on gsm8k: the later
    // roles read it so, and the guard for the comparison does not apply. A round that does not say changes nothing.
    const afterAll = await run(scripted, { ...noText, 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), text_model: true,
      server_code_changed: true, gates: { issue_repro: 'pass', G2: 'pass 0.893 vs 0.895 (1319 q); the model answers text questions, output_script not run' } }) });
    const seen = (r, key) => (r.calls.find((c) => c.key === key) || { ins: {} }).ins.text_model;
    check(afterAll.result.status === 'ready_for_review' && seen(afterAll, 'verify_engineer:verify') === false
      && seen(afterAll, 'perf_engineer:perf_eval') === true && seen(afterAll, 'reviewer:review') === true,
      `a model that answers text questions after all is one for the roles after Verify: ${afterAll.result.status}, ${
        JSON.stringify([seen(afterAll, 'verify_engineer:verify'), seen(afterAll, 'perf_engineer:perf_eval'), seen(afterAll, 'reviewer:review')])}`);
    const silent = await run(scripted, { ...noText, 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true,
      gates: { issue_repro: 'pass', G2: "pass: 16 images match the base's" } }) });
    check(silent.result.status === 'ready_for_review' && seen(silent, 'perf_engineer:perf_eval') === false && seen(silent, 'reviewer:review') === false,
      `a round that does not say leaves what Setup said: ${silent.result.status}, ${JSON.stringify([seen(silent, 'perf_engineer:perf_eval'), seen(silent, 'reviewer:review')])}`);
    const silentSkip = await run(scripted, { ...noText, 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: true,
      gates: { issue_repro: 'pass', G2: 'not run' } }) });
    check(silentSkip.result.status === 'blocked' && silentSkip.result.stopped_at === 'Verify',
      `and Setup's word is enough for the guard: a skipped comparison is not accepted (${silentSkip.result.status} at ${silentSkip.result.stopped_at})`);
    const testsOnly = await run({ mode: 'issue', task: 'i' }, found(false));
    check(testsOnly.result.status === 'ready_for_review' && !testsOnly.keys.includes('perf_engineer:perf_eval'),
      `a fix to tests, documentation or CI files alone has no G2, and needs no script: ${testsOnly.result.status}`);
  }],
  ['ci: the fix for a model that answers no text questions is asked for its output comparison as an issue\'s is', async () => {
    const noText = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), text_model: false }) };
    const none = await run({ mode: 'ci', task: 'c' }, noText);
    check(none.result.status === 'needs_input' && none.result.stopped_at === 'Setup'
      && eqList(((none.result.next || {}).ask || []).map((q) => q.field), ['output_script', 'text_model']) && !none.keys.includes('ci_guardian:classify'),
      `asked after Setup, before the failure is classified: ${none.result.status} at ${none.result.stopped_at}`);
    const given = await run({ mode: 'ci', task: 'c', output_script: '/s/outputs.sh' }, noText);
    const ve = given.calls.find((c) => c.key === 'verify_engineer:verify');
    check(given.result.status === 'ready_for_review' && ve && ve.ins.output_script === '/s/outputs.sh' && ve.ins.text_model === false,
      `with the script the fix is verified on it: ${given.result.status}, ${ve && ve.ins.output_script}`);
    for (const stop of ['Classify', 'Bisect']) {
      const r = await run({ mode: 'ci', task: 'c', stop_after: stop }, noText);
      check(r.result.status === 'stopped' && r.result.stopped_at === stop, `a run that stops after ${stop} is not asked: ${r.result.status} at ${r.result.stopped_at}`);
    }
    let classified = false;
    const lifted = await run({ mode: 'ci', task: 'c', stop_after: 'Bisect' }, {
      ...noText,
      'ci_guardian:classify': () => {
        classified = true;
        return { failure_class: 'code_regression', failing_test_cmd: 'pytest test_x.py', window: 'a..b', evidence: 'new regression', triage_path: `${RUN}/ci_triage.md` };
      },
    }, { control: () => (classified ? { stop_after: '' } : {}) });
    check(lifted.result.status === 'needs_input' && lifted.result.stopped_at === 'Bisect'
      && eqList(((lifted.result.next || {}).ask || []).map((q) => q.field), ['output_script', 'text_model']) && !lifted.keys.includes('implementer:implement'),
      `a stop the control file lifts starts no fix without it: ${lifted.result.status} at ${lifted.result.stopped_at}`);
  }],
  ['issue: a fix that changes code the server runs is measured for speed, and one to tests, documentation or CI files alone is not', async () => {
    const NO_SLOWER = /^no gain is claimed: no slower than the baseline beyond the noise band, on the run's client$/;
    const verified = (changed) => ({ 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: changed }) });
    const measured = (out) => ({ 'perf_engineer:perf_eval': () => ({ claim_reproduced: true, held_out_ok: true, guards_ok: true,
      workload_unchanged: true, path_ok: true, results: [], ...out }) });
    const perfNote = (r) => r.result.phases.filter((p) => p.phase === 'Performance');
    for (const [said, answers] of [['says nothing of its diff', {}], ['changes code the server runs', verified(true)]]) {
      const r = await run({ mode: 'issue', task: 'i' }, { ...answers, ...measured({ summary: '+0.4% output tok/s, within noise' }) });
      const pe = r.calls.find((c) => c.key === 'perf_engineer:perf_eval');
      const rv = r.calls.find((c) => c.key === 'reviewer:review');
      check(r.result.status === 'ready_for_review' && pe && NO_SLOWER.test(pe.ins.claim),
        `a fix that ${said} is measured, and the claim is that it is no slower: ${r.result.status}, ${pe && pe.ins.claim}`);
      check(rv && NO_SLOWER.test(rv.ins.claim) && perfNote(r).some((p) => p.verdict === 'pass' && p.summary.includes('within noise')),
        `the reviewer reads the same claim, and the run record has the measurement: ${rv && rv.ins.claim}`);
    }
    const tests = await run({ mode: 'issue', task: 'i' }, verified(false));
    const rv = tests.calls.find((c) => c.key === 'reviewer:review');
    check(tests.result.status === 'ready_for_review' && !tests.keys.includes('perf_engineer:perf_eval') && !tests.phases.includes('Performance'),
      `a fix to tests, documentation or CI files alone is not measured: ${tests.result.status}, ${tests.phases}`);
    check(eqList(perfNote(tests).map((p) => `${p.verdict}: ${p.summary}`), ['not_run: not run: no code the server runs changed']),
      `the run record says that G5 was not run, and why, once: ${JSON.stringify(perfNote(tests))}`);
    check(eqList(tests.route, tests.phases) && rv && !rv.ins.claim && rv.ins.server_code_changed === false,
      `the route is logged again without Performance, and the reviewer reads no claim: ${tests.route} | ${rv && JSON.stringify(rv.ins.claim)}`);
    const slower = await run({ mode: 'issue', task: 'i' }, measured({ claim_reproduced: false, summary: '-6% output tok/s (median of 3)' }));
    check(slower.result.status === 'blocked' && slower.result.stopped_at === 'Performance' && !slower.keys.includes('implementer:rollback')
      && !slower.keys.includes('reviewer:review'),
      `a fix that is slower than the base stops at Performance, for a human, and nothing is rolled back: ${slower.result.status} at ${slower.result.stopped_at}`);
    // The base cannot serve the configuration (the crash being fixed), and the run knows no commit that did: the
    // fix's numbers have nothing to be judged against, and are reported.
    const alone = await run({ mode: 'issue', task: 'i' }, measured({ claim_reproduced: false, no_baseline: 'the base does not start on this configuration',
      summary: '1820 output tok/s (median of 3)' }));
    check(alone.result.status === 'ready_for_review'
      && perfNote(alone).some((p) => p.verdict === 'pass' && p.summary.startsWith('reported, not judged: no baseline (the base does not start')),
      `a fix with no baseline is reported, not judged: ${alone.result.status}, ${JSON.stringify(perfNote(alone))}`);
    const perfIssue = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'performance', action: 'reproduce', triage_path: `${RUN}/t.md` }),
      'issue_triager:reproduce': () => ({ reproduced: true, repro_cmd: 'bash bench.sh', perf_claim: 'decode tok/s back to 2400 at c32 (v0.5.21)',
        evidence: '1710 tok/s 3/3' }) };
    const number = await run({ mode: 'issue', task: 'i' }, { ...perfIssue, ...verified(false) });
    const ne = number.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(number.result.status === 'ready_for_review' && ne && ne.ins.claim === 'decode tok/s back to 2400 at c32 (v0.5.21)',
      `a performance issue is measured whatever its fix changes, on the number it must restore: ${number.result.status}, ${ne && ne.ins.claim}`);
    const unrestored = await run({ mode: 'issue', task: 'i' }, { ...perfIssue,
      ...measured({ claim_reproduced: false, no_baseline: 'the base does not start', summary: '1750 tok/s' }) });
    check(unrestored.result.status === 'blocked' && unrestored.result.stopped_at === 'Performance',
      `a number that must come back is its own measure: no baseline excuses it (${unrestored.result.status} at ${unrestored.result.stopped_at})`);
    // A stop named for Performance still ends a run whose fix is not measured.
    const stopped = await run({ mode: 'issue', task: 'i', stop_after: 'Performance' }, verified(false));
    check(stopped.result.status === 'stopped' && stopped.result.stopped_at === 'Verify' && !stopped.keys.includes('reviewer:review')
      && stopped.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'stopped' && /stop_after=Performance: G5 is not run/.test(p.summary)),
      `stop_after=Performance ends an unmeasured fix after Verify, and says why: ${stopped.result.status} at ${stopped.result.stopped_at}`);
    const stoppedMeasured = await run({ mode: 'issue', task: 'i', stop_after: 'Performance' });
    check(stoppedMeasured.result.status === 'stopped' && stoppedMeasured.result.stopped_at === 'Performance'
      && stoppedMeasured.keys.includes('perf_engineer:perf_eval'), `a measured one stops after Performance: ${stoppedMeasured.result.stopped_at}`);
    // What the review asks for can add code the server runs to a fix that had none: G5 runs once a Verify round
    // no longer says that the fix changes none, also when that round says nothing of the diff.
    const grown = await run({ mode: 'issue', task: 'i' }, {
      'verify_engineer:verify': (ins, n) => ({ ...DEFAULTS['verify_engineer:verify'](), ...(n > 1 ? {} : { server_code_changed: false }) }),
      'reviewer:review': (ins, n) => (n === 1
        ? { verdict: 'changes_requested', findings: [{ severity: 'major', issue: 'the guard belongs in the scheduler' }], work_packages: [WP('R1')],
          review_path: `${RUN}/review.md` }
        : DEFAULTS['reviewer:review']()),
    });
    const claims = grown.calls.filter((c) => c.key === 'reviewer:review').map((c) => c.ins.claim);
    check(grown.result.status === 'ready_for_review'
      && eqList(grown.phases.slice(grown.phases.indexOf('Verify')), ['Verify', 'Review', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Reply', 'Report']),
      `a fix that comes to change server code after a review is measured then: ${grown.phases}`);
    check(!claims[0] && NO_SLOWER.test(claims[1]) && grown.route.includes('Performance') && grown.route.length === 11,
      `the second review reads the claim, and the route has Performance again: ${JSON.stringify(claims)} | ${grown.route}`);
  }],
  ['ci: a fix is measured as an issue\'s is, and a failure on a number the test measures always is, on that number', async () => {
    const NO_SLOWER = /^no gain is claimed: no slower than the baseline beyond the noise band, on the run's client$/;
    const verified = (changed) => ({ 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), server_code_changed: changed }) });
    const classified = (out) => ({ 'ci_guardian:classify': () => ({ ...DEFAULTS['ci_guardian:classify'](), ...out }) });
    const fix = await run({ mode: 'ci', task: 'c' });
    const pe = fix.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(fix.result.status === 'ready_for_review' && pe && NO_SLOWER.test(pe.ins.claim),
      `a ci fix is measured, and the claim is that it is no slower: ${fix.result.status}, ${pe && pe.ins.claim}`);
    const testBug = await run({ mode: 'ci', task: 'c' }, { ...classified({ failure_class: 'test_bug' }), ...verified(false) });
    check(testBug.result.status === 'ready_for_review' && !testBug.keys.includes('perf_engineer:perf_eval')
      && testBug.result.phases.some((p) => p.phase === 'Performance' && p.verdict === 'not_run')
      && eqList(testBug.phases, ['Setup', 'Classify', 'Bisect', 'Implement', 'Verify', 'Review', 'PR', 'Report']) && eqList(testBug.route, testBug.phases),
      `a fix to a test alone is not measured, and the run says so: ${testBug.phases}`);
    const claim = 'output throughput back above 1100 tok/s in test_bench_serving default (1180 in the last green run)';
    const perf = { performance: true, perf_claim: claim };
    for (const [what, answers] of [['code the server runs', verified(true)], ['only the test', verified(false)]]) {
      const r = await run({ mode: 'ci', task: 'c' }, { ...classified(perf), ...answers });
      const e = r.calls.find((c) => c.key === 'perf_engineer:perf_eval');
      const rv = r.calls.find((c) => c.key === 'reviewer:review');
      check(r.result.status === 'ready_for_review' && e && e.ins.claim === claim && rv && rv.ins.claim === claim,
        `a performance failure whose fix changes ${what} is measured, on the number it must restore: ${r.result.status}, ${e && e.ins.claim}`);
      check(r.result.phases.some((p) => p.phase === 'Classify' && p.summary.startsWith('performance: ')), 'and the run record names it a performance failure');
    }
    // A threshold moved in the test restores nothing: the number is measured, and the run stops for a human.
    const moved = await run({ mode: 'ci', task: 'c' }, { ...classified({ ...perf, failure_class: 'test_bug' }), ...verified(false),
      'perf_engineer:perf_eval': () => ({ claim_reproduced: false, held_out_ok: true, guards_ok: true, workload_unchanged: true, path_ok: true,
        summary: '1012 tok/s on the fix, 1009 on the base, 1180 at the culprit\'s parent' }) });
    check(moved.result.status === 'blocked' && moved.result.stopped_at === 'Performance' && !moved.keys.includes('implementer:rollback'),
      `a fix that leaves the number where it fell stops at Performance, and nothing is rolled back: ${moved.result.status} at ${moved.result.stopped_at}`);
    const noNumber = await run({ mode: 'ci', task: 'c' }, classified({ performance: true }));
    check(noNumber.result.status === 'blocked' && noNumber.result.stopped_at === 'Classify' && !noNumber.keys.includes('ci_guardian:bisect')
      && /without a perf_claim/.test(JSON.stringify(noNumber.result.phases)),
      `a performance failure without the number to restore stops before the bisect: ${noNumber.result.status} at ${noNumber.result.stopped_at}`);
    const flaky = await run({ mode: 'ci', task: 'c' }, classified({ performance: true, failure_class: 'flaky', failing_test_cmd: '' }));
    check(flaky.result.status === 'handed_off', `a flaky one is handed over as any other, with no number asked of it: ${flaky.result.status}`);
  }],
  ['ci: a failure on a score the test measures is an accuracy problem: its score is measured whatever the fix changes, and no round is accepted without it', async () => {
    const claim = 'GSM8K back to 0.93 on GLM-5.3-Flash in test_gsm8k (0.94 in the last green run)';
    const classified = (out) => ({ 'ci_guardian:classify': () => ({ ...DEFAULTS['ci_guardian:classify'](), ...out }) });
    const verified = (out) => ({ 'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), ...out }) });
    const accuracy = classified({ accuracy: true, accuracy_claim: claim });
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const restored = { accuracy_claim: "pass 0.936, the claim is 0.93 (the test's GSM8K, 200 q)" };
    const unmeasured = { gates: { G2: 'not run: no code the server runs changed' }, server_code_changed: false };
    const stopsAtVerify = (r) => r.result.status === 'blocked' && r.result.stopped_at === 'Verify' && !r.keys.includes('reviewer:review');
    const ok = await run({ mode: 'ci', task: 'c' }, { ...accuracy, ...verified({ gates: restored }) });
    const ve = ok.calls.find((c) => c.key === 'verify_engineer:verify');
    check(ok.result.status === 'ready_for_review' && ve && ve.ins.accuracy_claim === claim,
      `the score the fix must restore reaches the verify engineer: ${ended(ok)}, ${ve && ve.ins.accuracy_claim}`);
    check(ok.result.phases.some((p) => p.phase === 'Classify' && p.summary.startsWith('accuracy: ')), 'and the run record names it an accuracy failure');
    // A threshold moved in the test: the failing test passes, the fix changes a test alone, and nothing measured the score.
    const moved = await run({ mode: 'ci', task: 'c' }, { ...classified({ accuracy: true, accuracy_claim: claim, failure_class: 'test_bug' }),
      ...verified(unmeasured) });
    check(stopsAtVerify(moved) && !moved.keys.includes('investigator:investigate') && /without the score coming back/.test(JSON.stringify(moved.result.phases)),
      `a round that passes without the score is not accepted, and nothing goes on to review: ${ended(moved)}`);
    const silent = await run({ mode: 'ci', task: 'c' }, { ...accuracy, ...verified({ gates: {} }) });
    check(stopsAtVerify(silent), `nor one that says nothing of it: ${ended(silent)}`);
    // Such a round is not an accepted one: where it does not say whether it left anything running, the GPUs are
    // checked after it, as after any round that failed.
    const checkedAfter = (r) => r.calls.some((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'after 0');
    const tidy = await run({ mode: 'ci', task: 'c' }, { ...accuracy, ...verified({ gates: {}, left_running: '' }) });
    check(checkedAfter(silent) && stopsAtVerify(tidy) && !checkedAfter(tidy) && !checkedAfter(ok),
      `a round turned down for its score that does not say what it left has its GPUs checked: ${[checkedAfter(silent), checkedAfter(tidy), checkedAfter(ok)]}`);
    // gsm8k against the base is G2's, and is not the score of the claim: an MMMU claim is not met by it.
    const gsm8k = await run({ mode: 'ci', task: 'c' }, { ...accuracy, ...verified({ gates: { G2: 'pass 0.893 vs 0.895 (1319 q)' } }) });
    check(stopsAtVerify(gsm8k) && /accuracy_claim is not reported/.test(JSON.stringify(gsm8k.result.phases)),
      `gsm8k against the base does not stand in for the score to restore: ${ended(gsm8k)}`);
    // Only "pass" is a pass: no other word the role may write.
    for (const word of ['fail 0.871, the claim is 0.93', 'failed: 0.871, the claim is 0.93', 'skipped: the test took too long', 'not run: no code changed']) {
      const said = await run({ mode: 'ci', task: 'c' }, { ...accuracy, ...verified({ gates: { accuracy_claim: word }, all_pass: true, failures: [] }) });
      check(stopsAtVerify(said), `a round that calls itself passed with accuracy_claim "${word}" is not accepted: ${ended(said)}`);
    }
    // The other way a round is accepted: failures that do not block. It is held to the score as well.
    const reportOnly = [{ gate: 'G3', blocking: false, evidence: 'a report-only item missed' }];
    const lenient = await run({ mode: 'ci', task: 'c' }, { ...classified({ accuracy: true, accuracy_claim: claim, failure_class: 'test_bug' }),
      ...verified({ ...unmeasured, all_pass: false, failures: reportOnly }) });
    check(stopsAtVerify(lenient), `a round whose only failures do not block is not accepted without the score either: ${ended(lenient)}`);
    const measured = await run({ mode: 'ci', task: 'c' }, { ...accuracy, ...verified({ gates: restored, all_pass: false, failures: reportOnly }) });
    check(measured.result.status === 'ready_for_review', `with the score measured, a report-only miss stops nothing: ${ended(measured)}`);
    // A score below the claim is never excused as a known issue: the base scores low too, and that is the failure being fixed.
    const below = { gates: { accuracy_claim: 'fail 0.871, the claim is 0.93' }, all_pass: false };
    const excused = await run({ mode: 'ci', task: 'c' }, { ...accuracy,
      ...verified({ ...below, failures: [{ gate: 'accuracy_claim', blocking: false, evidence: 'the base scores 0.87 as well: known issue' }] }) });
    check(stopsAtVerify(excused), `a score that failed without blocking is not accepted: ${ended(excused)}`);
    const baseToo = () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-9', title: 'the base fails the same way' }, summary: 'the base fails the same way' });
    for (const gate of ['accuracy_claim', 'failing_test']) {
      // failing_test runs first: where the fix restores nothing, the round can end on it before the score is measured.
      const onBase = await run({ mode: 'ci', task: 'c' }, { ...accuracy,
        ...verified({ ...below, failures: [{ gate, blocking: true, evidence: '0.871 on the fix' }] }), 'investigator:investigate': baseToo });
      check(onBase.result.status === 'blocked' && onBase.keys.filter((k) => k === 'verify_engineer:verify').length === 1
        && !(onBase.result.known_issues || []).some((k) => k.id === 'KI-9') && !onBase.keys.includes('issue_triager:spinoff')
        && /not a known issue/.test(JSON.stringify(onBase.result.phases)),
        `${gate} failing as on the base is the failure itself: no known issue, no issue drafted for it, and the run stops for a human: ${ended(onBase)}`);
    }
    // A fix that restores too little gets its repair round: the investigator says what it misses, and only where it
    // cannot (or calls the failure the baseline's) does the run stop for a human.
    const repair = await run({ mode: 'ci', task: 'c' }, { ...accuracy,
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { ...DEFAULTS['verify_engineer:verify'](), ...below, failures: [{ gate: 'accuracy_claim', blocking: true, evidence: '0.871 on the fix' }] }
        : { ...DEFAULTS['verify_engineer:verify'](), gates: restored }),
      'investigator:investigate': () => ({ verdict: 'fix_needed', work_packages: [WP('FIX1')], summary: 'the fix misses the second code path' }) });
    check(repair.result.status === 'ready_for_review' && repair.keys.filter((k) => k === 'verify_engineer:verify').length === 2
      && repair.keys.filter((k) => k === 'implementer:implement').length === 2,
      `an incomplete fix is repaired and measured again: ${ended(repair)}`);
    const stuck = await run({ mode: 'ci', task: 'c' }, { ...accuracy,
      ...verified({ ...below, failures: [{ gate: 'accuracy_claim', blocking: true, evidence: '0.871 on the fix' }] }),
      'investigator:investigate': () => ({ verdict: 'inconclusive', summary: 'the threshold may be one no commit ever met' }) });
    check(stuck.result.status === 'blocked' && stuck.result.stopped_at === 'Verify' && !(stuck.result.known_issues || []).length,
      `where the investigator cannot say what the fix misses, the run stops for a human: ${ended(stuck)}`);
    // Any other gate that fails on the base as well is a known issue, as before: G2's gsm8k among them.
    for (const gate of ['G0', 'G2']) {
      const other = await run({ mode: 'ci', task: 'c' }, { ...accuracy,
        'verify_engineer:verify': (ins, n) => (n === 1
          ? { ...DEFAULTS['verify_engineer:verify'](), gates: restored, all_pass: false,
            failures: [{ gate, blocking: true, evidence: 'fails on the base too' }] }
          : { ...DEFAULTS['verify_engineer:verify'](), gates: restored }),
        'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-8', title: 'on the base too' }, summary: 'on the base too' }) });
      check(other.result.status === 'ready_for_review' && (other.result.known_issues || []).some((k) => k.id === 'KI-8'),
        `${gate} failing on the base is still a known issue, and is not taken for the claim: ${ended(other)}`);
    }
    const plain = await run({ mode: 'ci', task: 'c' }, { ...classified({ failure_class: 'test_bug' }), ...verified(unmeasured) });
    const pv = plain.calls.find((c) => c.key === 'verify_engineer:verify');
    check(plain.result.status === 'ready_for_review' && pv && !pv.ins.accuracy_claim,
      `any other fix to a test alone goes without G2 as before: ${ended(plain)}`);
    const noScore = await run({ mode: 'ci', task: 'c' }, classified({ accuracy: true }));
    check(noScore.result.status === 'blocked' && noScore.result.stopped_at === 'Classify' && !noScore.keys.includes('ci_guardian:bisect')
      && /without an accuracy_claim/.test(JSON.stringify(noScore.result.phases)),
      `an accuracy failure without the score to restore stops before the bisect: ${ended(noScore)}`);
    const flaky = await run({ mode: 'ci', task: 'c' }, classified({ accuracy: true, failure_class: 'flaky', failing_test_cmd: '' }));
    check(flaky.result.status === 'handed_off', `a flaky one is handed over as any other, with no score asked of it: ${ended(flaky)}`);
    const both = await run({ mode: 'ci', task: 'c' }, { ...classified({ accuracy: true, accuracy_claim: claim, performance: true,
      perf_claim: 'output throughput back above 1100 tok/s' }), ...verified({ gates: restored }) });
    const pe = both.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(both.result.status === 'ready_for_review' && pe && pe.ins.claim === 'output throughput back above 1100 tok/s'
      && both.result.phases.some((p) => p.phase === 'Classify' && p.summary.startsWith('performance: accuracy: ')),
      `a test that measures a speed and a score has both to restore: ${ended(both)}`);
  }],
  ['implement: done without a commit is a failed round', async () => {
    const r = await run({ mode: 'feature', task: 't', max_fix_rounds: 1 }, {
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: '', unit_test_cmd: 'pytest -q t.py' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Implement', `status ${r.result.status}`);
    check(!r.keys.includes('test_engineer:unit'), 'nothing to test without a commit');
    const imp = r.result.phases.find((p) => p.phase === 'Implement');
    check(imp && imp.summary.includes('without a commit'), `reason recorded: ${imp && imp.summary}`);
  }],
  ['rollback: an unclean rollback goes on the attention list of the report', async () => {
    const r = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', failure_summary: 'wrong' }),
      'implementer:rollback': () => ({ wp: 'WP1', reset_to: 'base', clean: false }),
    });
    check(r.result.status === 'blocked' && r.result.attention.length === 1 && r.result.attention[0].wp === 'WP1',
      `attention ${JSON.stringify(r.result.attention)}`);
    const rep = r.calls.find((c) => c.key === 'director:report');
    check(rep && Array.isArray(rep.ins.attention) && rep.ins.attention.length === 1, 'the report sees what a human must clean up');
    const clean = await run({ mode: 'feature', task: 't', max_fix_rounds: 0 }, {
      'test_engineer:unit': (ins) => ({ wp: ins.work_package.id, unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', failure_summary: 'wrong' }),
    });
    check(clean.result.attention.length === 0, 'a clean rollback needs no attention');
  }],
  ['issue: reproduce, diagnose, fix, verify with the reproduction as a gate', async () => {
    const r = await run({ mode: 'issue', task: 'https://github.com/sgl-project/sglang/issues/38849' });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Triage', 'Reproduce', 'Diagnose', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Reply', 'Report']),
      `phases ${r.phases}`);
    check(r.heads[9].startsWith('=== PHASE 10/11 [##########-]: Reply ===') && r.heads[10].startsWith('=== PHASE 11/11 [###########]: Report ==='),
      `the issue route numbers Reply and Report: ${r.heads[9]} | ${r.heads[10]}`);
    const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(v && JSON.stringify(v.ins.extra_gates).includes('issue_repro'), 'issue_repro gate passed to verify');
    check(r.result.priority === 'P0', 'priority recorded');
  }],
  ['issue: a reproduction has a long call\'s limit; one whose arms would not fit says what it needs and runs again with it, once', async () => {
    const left = { reproduced: false, repro_cmd: 'bash repro.sh', evidence: 'arm 1 of 3 clean', needs_min: 500 };
    const r = await run({ mode: 'issue', task: 't' }, {
      'issue_triager:reproduce': (ins, n) => (n === 1 ? left : { reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'arm 3 failed' }),
    });
    const limits = r.calls.filter((c) => c.key === 'issue_triager:reproduce').map((c) => c.ins.time_limit_min);
    check(eqList(limits, [360, 500]), `the long default, then the limit asked for: ${limits}`);
    check(r.result.phases.some((p) => p.phase === 'Reproduce' && p.verdict === 'more_time'
      && /the reproduction needs 500 min and had 360: run again with a 500-min limit/.test(p.summary)), 'the extension is in the report');
    check(r.keys.includes('investigator:diagnose') && r.result.status === 'ready_for_review', `goes on once reproduced: ${r.result.status}`);
    const short = await run({ mode: 'issue', task: 't' }, { 'issue_triager:reproduce': () => left });
    check(short.keys.filter((k) => k === 'issue_triager:reproduce').length === 2 && !short.keys.includes('investigator:diagnose'),
      'more time once only');
    check(short.result.status === 'blocked' && short.result.stopped_at === 'Reproduce' && short.result.phases.some((p) => p.phase === 'Reproduce'
      && /needs 500 min; its limit is 500 min \(the limit it asked for\)/.test(p.summary)), `still short is not "not reproduced": ${short.result.status}`);
    const done = await run({ mode: 'issue', task: 't' }, {
      'issue_triager:reproduce': () => ({ reproduced: true, repro_cmd: 'bash repro.sh', evidence: 'arm 1 failed', needs_min: 500 }),
    });
    check(done.keys.filter((k) => k === 'issue_triager:reproduce').length === 1, 'a reproduction that showed the bug needs no more time');
    // the reporter's arm failed before the time ran out; the call with more time ran only main's and left it out
    const split = await run({ mode: 'issue', task: 't' }, {
      'issue_triager:reproduce': (ins, n) => (n === 1
        ? { reproduced: false, reproduced_on_reporter: true, repro_cmd: 'bash repro.sh', evidence: 'reporter arm failed', needs_min: 500 }
        : { reproduced: false, repro_cmd: 'bash repro.sh', evidence: 'main arm clean' }),
    });
    const second = split.calls.filter((c) => c.key === 'issue_triager:reproduce')[1];
    check(second && second.ins.earlier_answer && second.ins.earlier_answer.reproduced_on_reporter === true,
      'the call with more time gets the earlier answer');
    check(split.result.status === 'fixed_on_main', `the earlier call's reporter arm still counts: ${split.result.status}`);
    const repPhases = split.result.phases.filter((p) => p.phase === 'Reproduce');
    check(repPhases.some((p) => p.verdict === 'reproduced_on_reporter' && /reporter arm failed/.test(p.summary))
      && repPhases.some((p) => /main arm clean/.test(p.summary)), 'each call\'s evidence is an entry of its own');
    const again = await run({ mode: 'issue', task: 't' }, {
      'issue_triager:reproduce': (ins, n) => (n === 1
        ? { reproduced: false, reproduced_on_reporter: true, repro_cmd: 'bash repro.sh', evidence: 'reporter arm failed', needs_min: 500 }
        : { reproduced: false, reproduced_on_reporter: false, repro_cmd: 'bash repro.sh', evidence: 'reporter and main arms clean' }),
    });
    check(again.result.status === 'fixed_on_main', `a reporter arm that failed once has shown it: ${again.result.status}`);
    // the call with more time may leave out what the earlier one gave: no schema retry, the earlier's repro_cmd stands
    const terse = await run({ mode: 'issue', task: 't' }, {
      'issue_triager:reproduce': (ins, n) => (n === 1 ? { ...left, reproduced_on_reporter: true } : { reproduced: false }),
    });
    check(terse.keys.filter((k) => k === 'issue_triager:reproduce').length === 2 && terse.result.status === 'fixed_on_main',
      `a continuation that names only its result is taken: ${terse.result.status}`);
    // stopped for time: the arms both calls ran stay in the result, and the closing calls get the repro_cmd
    const kept = short.result.phases.filter((p) => p.phase === 'Reproduce' && p.verdict === 'partial');
    check(kept.length === 2 && kept.every((p) => /arm 1 of 3 clean/.test(p.summary)), `partial answers kept: ${kept.length}`);
    const reply = short.calls.find((c) => c.key === 'issue_triager:reply');
    check(reply && reply.ins.repro_cmd === 'bash repro.sh', `the reply knows the reproduction: ${reply && reply.ins.repro_cmd}`);
    // asking for more than twice its limit: no extension the run lock would not cover; a human gives a timeout
    const big = await run({ mode: 'issue', task: 't' }, { 'issue_triager:reproduce': () => ({ ...left, needs_min: 800 }) });
    check(big.keys.filter((k) => k === 'issue_triager:reproduce').length === 1 && big.result.status === 'blocked'
      && big.result.phases.some((p) => /needs 800 min; its limit is 360 min \(more than 2 times its limit\)/.test(p.summary)),
    'more time is at most twice the limit');
    // With stress on, a Verify round gets the days G3 needs. The reproduction is no G3: it still gets at most
    // twice its limit.
    const g3 = await run({ mode: 'issue', task: 't', stress: true, server_script: '/s/server.sh', client_script: '/s/client.sh' },
      { 'issue_triager:reproduce': () => ({ ...left, needs_min: 9210 }) });
    check(g3.keys.filter((k) => k === 'issue_triager:reproduce').length === 1 && g3.result.status === 'blocked'
      && g3.result.phases.some((p) => p.summary.includes('needs 9210 min; its limit is 360 min (more than 2 times its limit)')),
      `with stress on a reproduction still gets at most twice its limit: ${g3.result.status} at ${g3.result.stopped_at}`);
    const given = await run({ mode: 'issue', task: 't', agent_timeout_ms: 7200000 }, { 'issue_triager:reproduce': () => left });
    const rep = given.calls.filter((c) => c.key === 'issue_triager:reproduce');
    check(rep.length === 1 && rep[0].ins.time_limit_min === 120 && given.result.status === 'blocked' && given.result.phases.some((p) =>
      p.phase === 'Reproduce' && /needs 500 min; its limit is 120 min \(agent_timeout_ms\)/.test(p.summary)), 'a timeout the user gave stays the limit');
  }],
  ['issue: the reply draft is rewritten from how the run ended, before the report', async () => {
    const r = await run({ mode: 'issue', task: 'i' });
    const reply = r.calls.find((c) => c.key === 'issue_triager:reply');
    check(reply && reply.ins.status === 'ready_for_review' && reply.ins.pr_body_path, 'the reply sees the outcome and the PR body');
    const at = r.keys.indexOf('issue_triager:reply');
    check(at >= 0 && at < r.keys.indexOf('director:report'), 'before the report');
    const rep = r.calls.find((c) => c.key === 'director:report');
    check(rep && rep.ins.reply_draft_path === `${RUN}/reply_draft.md` && r.result.reply_draft_path === `${RUN}/reply_draft.md`,
      'the report and the result name the rewritten draft');
    const failed = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:reply': () => null });
    check(failed.result.status === 'ready_for_review' && failed.result.reply_draft_path === `${RUN}/reply.md`,
      `a failed rewrite keeps the Triage draft and the report: ${failed.result.reply_draft_path}`);
    const fixed = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:reproduce': () => ({ reproduced: false,
      reproduced_on_reporter: true, repro_cmd: 'bash repro.sh', evidence: 'reporter 3/3 crash; main 6/6 pass' }) });
    const fr = fixed.calls.find((c) => c.key === 'issue_triager:reply');
    check(fr && fr.ins.status === 'fixed_on_main' && fr.ins.stopped_at === 'Reproduce', 'a conclusion without a fix gets its reply too');
    const early = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': () => null });
    check(!early.keys.includes('issue_triager:reply'), 'no triage, no reply to rewrite');
  }],
  ['issue: the reviewer checks the reply draft against the run; what it finds is rewritten once, and what is left the user hears of', async () => {
    const clean = await run({ mode: 'issue', task: 'i' });
    const chk = clean.calls.find((c) => c.key === 'reviewer:reply');
    check(chk && chk.ins.reply_draft_path === `${RUN}/reply_draft.md` && chk.ins.status === 'ready_for_review',
      'the reviewer reads the rewritten draft and how the run ended');
    check(clean.keys.indexOf('reviewer:reply') > clean.keys.indexOf('issue_triager:reply')
      && clean.keys.indexOf('reviewer:reply') < clean.keys.indexOf('director:report'), 'after the draft, before the report');
    check(!chk.prompt.includes('Return it in\n`leads`'), 'a closing phase hands on no leads');
    check(clean.result.next.user.some((u) => u.startsWith('post the reply draft on the issue:')), 'a clean draft is the user\'s to post');
    const finding = { claim: 'a human reviewed the fix', issue: 'nobody did: the PR is a draft for review', evidence: 'run.json' };
    const fixed = await run({ mode: 'issue', task: 'i', review_model: 'other-model' }, {
      'reviewer:reply': (ins, n) => ({ findings: n === 1 ? [finding] : [], check_path: `${RUN}/reply_check.md` }),
      'issue_triager:reply': (ins, n) => ({ reply_draft_path: `${RUN}/reply_draft${n === 1 ? '' : '_2'}.md` }),
    });
    const rewrite = fixed.calls.filter((c) => c.key === 'issue_triager:reply')[1];
    check(rewrite && JSON.stringify(rewrite.ins.reply_findings).includes('a human reviewed the fix'), 'the findings go back to the triager');
    check(fixed.calls.filter((c) => c.key === 'reviewer:reply').map((c) => c.model).join() === 'other-model,other-model',
      'review_model reaches the reply check too');
    check(fixed.result.reply_draft_path === `${RUN}/reply_draft_2.md` && fixed.result.next.user.some((u) => u.startsWith('post the reply draft')),
      `the rewritten draft, checked clean: ${fixed.result.reply_draft_path}`);
    check(fixed.result.phases.some((p) => p.phase === 'Reply' && p.verdict === 'checked'), 'the check is in the record');
    const left = await run({ mode: 'issue', task: 'i' }, { 'reviewer:reply': () => ({ findings: [finding], check_path: `${RUN}/reply_check.md` }) });
    check(left.keys.filter((k) => k === 'reviewer:reply').length === 2 && left.keys.filter((k) => k === 'issue_triager:reply').length === 2,
      'one rewrite, checked once more, no further round');
    const say = (left.result.next.user || []).find((u) => u.includes('reply draft'));
    check(say && say.startsWith('read the reply draft against what the run showed before posting it') && say.includes('nobody did'),
      `what is left reaches the user: ${say}`);
    const unchecked = await run({ mode: 'issue', task: 'i' }, { 'reviewer:reply': () => null });
    const u = (unchecked.result.next.user || []).find((x) => x.includes('reply draft'));
    check(unchecked.result.status === 'ready_for_review' && u && u.includes('not checked'), `a draft nobody checked is not offered for posting as is: ${u}`);
    const blocked = await run({ mode: 'issue', task: 'i', max_investigate_rounds: 0 }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'issue_repro', failure_class: 'crash' }] }),
    });
    check(blocked.result.stopped_at === 'Verify' && blocked.keys.includes('reviewer:reply')
      && !blocked.result.next.say.includes('only what the run showed'),
      `next.say names where the run ended, not the reply check after it: ${blocked.result.next.say}`);
    const replyLine = (r) => (r.result.next.user || []).find((x) => x.includes('reply draft'));
    const doc = (role) => phaseSection(readFileSync(path.join(INFERPILOT, 'roles', `${role}.md`), 'utf8'), 'reply').replace(/\s+/g, ' ');
    check(doc('reviewer').includes('no promised date (a date the run recorded, such as an image tag\'s, is a fact'),
      'a date the run recorded is told; only a promised one is out');
    const noRecord = replyLine(await run({ mode: 'issue', task: 'i' }, { 'reviewer:reply': () => ({ findings: [], check_path: ' ' }) }));
    check(noRecord && !noRecord.startsWith('post the reply draft') && noRecord.includes('wrote no reply_check.md'),
      `a check that wrote no record of itself is none: ${noRecord}`);
    const stale = replyLine(await run({ mode: 'issue', task: 'i' }, {
      'reviewer:reply': (ins, n) => (n === 1 ? { findings: [finding], check_path: `${RUN}/reply_check.md` } : { findings: [], check_path: '' }),
      'issue_triager:reply': (ins, n) => ({ reply_draft_path: `${RUN}/reply_draft${n === 1 ? '' : '_2'}.md` }) }));
    check(stale && stale.includes('wrote no reply_check.md') && !stale.includes(`(${RUN}/reply_check.md)`),
      `the first round's record is not given for the second check: ${stale}`);
    const claimless = await run({ mode: 'issue', task: 'i' }, {
      'reviewer:reply': () => ({ findings: [{ claim: '', issue: 'the ledger has 2/2, the draft 3/3' }], check_path: `${RUN}/reply_check.md` }) });
    const cl = replyLine(claimless);
    check(claimless.keys.filter((k) => k === 'issue_triager:reply').length === 2 && cl && !cl.startsWith('post the reply draft')
      && cl.includes('a claim the reviewer did not quote: the ledger has 2/2'), `a finding that quotes no claim is a finding still: ${cl}`);
    const blank = await run({ mode: 'issue', task: 'i' }, {
      'reviewer:reply': () => ({ findings: [{ claim: '', issue: '', evidence: 'experiment_ledger.md, Unit tests' }], check_path: `${RUN}/reply_check.md` }) });
    const bl = replyLine(blank);
    check(blank.keys.filter((k) => k === 'issue_triager:reply').length === 2 && bl && !bl.startsWith('post the reply draft')
      && bl.includes('a claim the reviewer did not quote: the reviewer did not say what the run shows (its evidence: experiment_ledger.md, Unit tests)'),
      `a finding with neither claim nor issue is a finding still, not a clean check: ${bl}`);
    check(blank.result.reply_findings.length === 1 && blank.result.reply_findings[0].evidence === 'experiment_ledger.md, Unit tests',
      'and what it did give is kept');
    for (const [given, what] of [['not written', 'words that are no path'], [`${RUN}/reply_draft.md`, 'the draft\'s own path'],
      [`${RUN}/../other_run/reply_check.md`, 'another run\'s record']]) {
      const elsewhere = replyLine(await run({ mode: 'issue', task: 'i' }, { 'reviewer:reply': () => ({ findings: [], check_path: given }) }));
      check(elsewhere && !elsewhere.startsWith('post the reply draft') && elsewhere.includes(`gave ${given} as its record, which is not this run's reply_check.md`)
        && !elsewhere.includes(`(${given})`), `${what} as check_path is no record of this run's check: ${elsewhere}`);
    }
    const slashes = replyLine(await run({ mode: 'issue', task: 'i' }, { 'reviewer:reply': () => ({ findings: [], check_path: `${RUN}//reply_check.md ` }) }));
    check(slashes && slashes.startsWith('post the reply draft'), `the record's path written with a doubled slash is the record still: ${slashes}`);
    const recheck = (second) => run({ mode: 'issue', task: 'i', agent_timeout_ms: 100 }, {
      'reviewer:reply': (ins, n) => (n === 1 ? { findings: [finding], check_path: `${RUN}/reply_check.md` } : second()),
      'issue_triager:reply': (ins, n) => ({ reply_draft_path: `${RUN}/reply_draft${n === 1 ? '' : '_2'}.md` }) });
    for (const [second, what] of [[() => null, 'returned nothing'],
      [async () => { await new Promise((r) => setTimeout(r, 400)); return { findings: [], check_path: `${RUN}/reply_check.md` }; }, 'timed out']]) {
      const gone = replyLine(await recheck(second));
      check(gone && gone.includes('not checked since it was rewritten: the reviewer returned nothing') && gone.includes(`${RUN}/reply_draft_2.md`)
        && !gone.includes('reply_check.md'), `a second check that ${what} does not leave the first draft's record beside the rewritten one: ${gone}`);
    }
    check(doc('reviewer').includes('with any other value the draft counts as not checked') && doc('reviewer').includes('Every entry of `findings` is a finding'),
      'the reviewer is told what its record\'s path and an empty finding mean');
    const halfway = replyLine(await run({ mode: 'issue', task: 'i' }, {
      'reviewer:reply': () => ({ findings: [finding], check_path: `${RUN}/reply_check.md` }),
      'issue_triager:reply': (ins, n) => (n === 1 ? { reply_draft_path: `${RUN}/reply_draft.md` } : null) }));
    check(halfway && halfway.includes('nobody did') && halfway.includes('rewritten halfway') && !halfway.includes('still be writing'),
      `a rewrite that returned nothing may have left the draft half done: ${halfway}`);
    const writing = replyLine(await run({ mode: 'issue', task: 'i', agent_timeout_ms: 100 }, {
      'reviewer:reply': () => ({ findings: [finding], check_path: `${RUN}/reply_check.md` }),
      'issue_triager:reply': async (ins, n) => {
        if (n > 1) await new Promise((r) => setTimeout(r, 400));
        return { reply_draft_path: `${RUN}/reply_draft.md` };
      } }));
    check(writing && writing.includes('issue_triager:reply#fix timed out and may still be writing it: stop it before reading or posting'),
      `a rewrite that timed out may be writing the draft still: ${writing}`);
    const cause = await run({ mode: 'issue', task: 'i' }, {
      'investigator:diagnose': () => ({ verdict: 'baseline_bug', root_cause: 'pre-existing on main', known_issue: { id: 'KI-008' } }) });
    const cr = cause.calls.find((c) => c.key === 'reviewer:reply');
    const ct = cause.calls.find((c) => c.key === 'issue_triager:reply');
    check(cause.result.known_issues.length === 1 && cause.result.known_issues[0].cause_of_this_issue === true
      && cr && cr.ins.known_issues[0].cause_of_this_issue === true,
      'the baseline bug Diagnose found is marked as the issue\'s own cause');
    check(ct && doc('reviewer').includes('the one with `cause_of_this_issue` is what Diagnose found the issue\'s own failure to be')
      && doc('issue_triager').includes('The one with `cause_of_this_issue` is the exception'),
      'the reply explains the issue\'s own cause as that, and the check does not flag it');
  }],
  ['issue: a report of a failure that another open issue has is answered, and is not worked on twice', async () => {
    const r = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'duplicate', duplicate_of: '#38849',
        reason: 'the same signature and failing path, on a second model', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
    });
    check(r.result.status === 'triaged' && r.result.stopped_at === 'Triage', `a duplicate ends at Triage: ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('issue_triager:reproduce') && !r.keys.includes('implementer:implement'), 'nothing is reproduced or fixed for it');
    check(!r.keys.includes('issue_triager:reply') && r.keys.includes('director:report') && r.result.reply_draft_path === `${RUN}/reply.md`,
      `the draft written at Triage is its reply: ${r.keys.filter((k) => /reply|report/.test(k))}, ${r.result.reply_draft_path}`);
    check(r.result.duplicate_of === '#38849'
      && r.result.phases.some((p) => p.phase === 'Triage' && p.verdict === 'duplicate' && p.summary.includes('duplicate of #38849; ')),
      `the result and the run record name the issue that has the failure: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Triage'))}`);
    // A duplicate ends before the Reply phase: without the original, or without the draft, it would end with no answer.
    for (const [lacks, drop] of [['the issue it duplicates', { duplicate_of: '' }], ['the issue it duplicates', { duplicate_of: undefined }],
      ['the issue it duplicates', { duplicate_of: 'unknown' }], ['the issue it duplicates', { duplicate_of: '#n' }],
      ['a reply draft', { reply_draft_path: '' }]]) {
      const bare = await run({ mode: 'issue', task: 'i' }, {
        'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'duplicate', duplicate_of: '#38849', reason: 'the same failure',
          triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md`, ...drop }),
      });
      check(bare.result.status === 'blocked' && bare.result.stopped_at === 'Triage'
        && bare.result.phases.some((p) => p.phase === 'Triage' && p.verdict === 'fail' && p.summary.includes(`a duplicate without ${lacks}`)),
        `a duplicate without ${lacks} is not accepted (${JSON.stringify(drop)}): ${bare.result.status} at ${bare.result.stopped_at}`);
    }
    // duplicate_of is read with a duplicate only: any other action is as it was.
    const other = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'needs_info', duplicate_of: '#1', triage_path: `${RUN}/t.md`,
        reply_draft_path: `${RUN}/reply.md` }),
    });
    check(other.result.status === 'triaged' && !other.result.duplicate_of, 'another action does not take it');
    // The original is named as an issue is: #<n>, <owner>/<repo>#<n>, or its URL.
    for (const [given, kept] of [['#38849', '#38849'], ['sgl-project/sglang#38849', 'sgl-project/sglang#38849'],
      ['https://github.com/sgl-project/sglang/issues/38849', 'sgl-project/sglang#38849']]) {
      const named = await run({ mode: 'issue', task: 'i' }, {
        'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'duplicate', duplicate_of: given, reason: 'the same failure',
          triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
      });
      check(named.result.status === 'triaged' && named.result.duplicate_of === kept, `${given} names the original: ${named.result.duplicate_of}`);
    }
  }],
  ['issue: the other problems of a report with several are offered as runs of their own', async () => {
    const others = [{ problem: 'GSM8K loses 4 points with the same flags', priority: 'P1', task: 'sgl-project/sglang#41299: the accuracy loss' },
      { problem: 'the server hangs on shutdown', priority: 'P2' }];
    const triaged = (list) => ({ 'issue_triager:triage': () => ({ priority: 'P0', category: 'crash', action: 'reproduce',
      reason: 'the crash, the most urgent of three', other_problems: list, triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) });
    const r = await run({ mode: 'issue', task: 'sgl-project/sglang#41299', model_path: '/models/m', stop_after: 'Reproduce' }, triaged(others));
    const start = r.result.next.start || [];
    check(start.length === 2 && start[0].task === others[0].problem && start[0].args.task === 'sgl-project/sglang#41299: the accuracy loss',
      `each other problem is offered with its task: ${JSON.stringify(start)}`);
    check(start[1].args.task === 'sgl-project/sglang#41299: the server hangs on shutdown',
      `one without a task of its own takes the issue and the problem's name: ${start[1] && start[1].args.task}`);
    check(start.every((x) => x.args.mode === 'issue' && x.args.inferpilot_dir === INFERPILOT && x.args.model_path === '/models/m'
      && !('stop_after' in x.args) && !('run_dir' in x.args) && !('resume_from' in x.args)),
      `each starts on this run's definition, and not where this run stops: ${JSON.stringify(start.map((x) => x.args))}`);
    check(r.result.other_problems.length === 2, 'the result lists them');
    const one = await run({ mode: 'issue', task: 'i' });
    check(!one.result.next.start && !one.result.other_problems, 'a report with one problem offers no run');
    // A follow-up of a follow-up names one problem, not two: the task is cut back to its issue, however it names it.
    for (const [task, issue] of [['sgl-project/sglang#41299: the accuracy loss', 'sgl-project/sglang#41299'], ['#41299: the crash', '#41299'],
      ['https://github.com/sgl-project/sglang/issues/41299: the crash at 32k', 'https://github.com/sgl-project/sglang/issues/41299'],
      ['https://github.com/sgl-project/sglang/issues/41299', 'https://github.com/sgl-project/sglang/issues/41299'],
      ['https://github.com/sgl-project/sglang/issues/41299/: the crash', 'https://github.com/sgl-project/sglang/issues/41299'],
      ['https://github.com/sgl-project/sglang/issues/41299?notification_referrer_id=1: the crash', 'https://github.com/sgl-project/sglang/issues/41299'],
      ['https://github.com/sgl-project/sglang/issues/41299#issuecomment-2771: the crash', 'https://github.com/sgl-project/sglang/issues/41299'],
      ['https://github.com/sgl-project/sglang/issues/41299#issuecomment-2771', 'https://github.com/sgl-project/sglang/issues/41299'],
      ['sglang#41299: the crash', 'sglang#41299'], ['sglang#41299', 'sglang#41299'],
      ['the crash a customer reported', 'the crash a customer reported']]) {
      const again = await run({ mode: 'issue', task, stop_after: 'Reproduce' }, triaged([{ problem: 'the server hangs on shutdown' }]));
      check(again.result.next.start[0].args.task === `${issue}: the server hangs on shutdown`,
        `a task already scoped to a problem ("${task}") offers the next one on the issue alone: ${again.result.next.start[0].args.task}`);
    }
    // The follow-up is the same work on the same issue: it keeps the operator's settings this run was given.
    const kept = await run({ mode: 'issue', task: 'i', stop_after: 'Reproduce', exp_root: '/data/exp', max_fix_rounds: 0, review_model: 'big',
      agent_timeout_ms: 7200000 }, triaged(others));
    const args = kept.result.next.start[0].args;
    check(args.exp_root === '/data/exp' && args.max_fix_rounds === 0 && args.review_model === 'big' && args.agent_timeout_ms === 7200000,
      `the operator's settings go with the follow-up: ${JSON.stringify(args)}`);
    check(!('max_work_packages' in r.result.next.start[0].args) && !('exp_root' in r.result.next.start[0].args), 'and none is made up where none was given');
    // A problem on another model takes nothing of what this run measured with: its own is asked for, as of any new task.
    const elsewhere = await run({ mode: 'issue', task: 'i', stop_after: 'Reproduce', workload: '{"isl":8192,"osl":1024,"conc":64}', gpu_ids: '0,1' },
      triaged([{ problem: 'DeepSeek-V4.1 loses accuracy at TP8', model: 'DeepSeek-V4.1, --tp-size 8' }, others[1]]));
    const [far, near] = elsewhere.result.next.start;
    check(far.model === 'DeepSeek-V4.1, --tp-size 8' && ['model_path', 'client_script', 'server_script', 'workload', 'gpu_ids'].every((k) => !(k in far.args))
      && far.args.framework_dir && far.args.mode === 'issue', `a problem on another model brings its own model, scripts and GPUs: ${JSON.stringify(far)}`);
    // Only the arguments start a run: what the report says of the problem's model goes with them, for the Intake.
    check(far.args.request.startsWith(`${far.args.task}. The report puts this problem on DeepSeek-V4.1, --tp-size 8:`) && !('request' in near.args),
      `the offered run carries the model the report names, in the words the Intake reads: ${far.args.request}`);
    // And as a field of its own, which Setup is given: it works before Triage, and reads nothing else of the report.
    check(far.args.reported_on === 'DeepSeek-V4.1, --tp-size 8' && !('reported_on' in near.args),
      `the offered run names the configuration for Setup too: ${far.args.reported_on}, ${near.args.reported_on}`);
    check(near.args.model_path === '/models/m' && near.args.client_script === '/s/client.sh' && near.args.gpu_ids === '0,1' && !('model' in near),
      `one on this run's model keeps them: ${JSON.stringify(near.args)}`);
    // The task itself names a problem on another model than its own: nothing is reproduced or measured on the wrong one.
    const wrong = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', workload: '{"isl":8192,"osl":1024,"conc":64}', gpu_ids: '0,1' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'wrong result', action: 'reproduce', model_mismatch: 'DeepSeek-V4.1, --tp-size 8',
        triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) });
    const again = wrong.result.next.rerun_with || {};
    check(wrong.result.status === 'needs_input' && wrong.result.stopped_at === 'Triage' && !wrong.keys.includes('issue_triager:reproduce')
      && (wrong.result.next.ask || [])[0].field === 'model_path' && /DeepSeek-V4\.1, --tp-size 8/.test(wrong.result.next.ask[0].question),
      `a task that names a problem on another model stops before Reproduce and asks for it: ${wrong.result.status} at ${wrong.result.stopped_at}`);
    check(again.model_path === '' && again.client_script === '' && again.workload === '' && again.gpu_ids === '' && 'model_path' in again.answers,
      `the task's own model, scripts and GPUs are cleared for the answer to take their place: ${JSON.stringify(again)}`);
    // The rest of the validated task goes with the rerun, and the words the Intake reads are the problem's
    // configuration, in place of the request that set the task up for another one.
    check(again.mode === 'issue' && again.task === 'sglang#41299: the TP8 accuracy loss' && again.framework_dir === '/tmp/sglang'
      && again.request.startsWith('sglang#41299: the TP8 accuracy loss. The report puts this problem on DeepSeek-V4.1, --tp-size 8:'),
      `the rerun keeps the rest of the task and names the problem's configuration for the Intake: ${JSON.stringify(again)}`);
    check(again.reported_on === 'DeepSeek-V4.1, --tp-size 8', `and for Setup, as a field of its own: ${again.reported_on}`);
    // What an earlier run was answered is cleared as well: the runner merges the answers, and they would come back.
    const mismatch = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'wrong result', action: 'reproduce',
      model_mismatch: 'DeepSeek-V4.1, --tp-size 8', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) };
    const answered = { mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', request: 'the TP8 accuracy loss of sglang#41299, on two GPUs',
      model_path: '', client_script: '', answers: { model_path: '/models/m', client_script: '/s/client_tp2.sh',
        workload: '{"isl":8192,"osl":1024,"conc":64}', gpu_ids: '0,1', goal: 'find the loss' } };
    const stale = await run(answered, { ...mismatch, 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as asked',
      task_def: { ...ins.given, apply_prs: ['#50000'] } }) });
    const next = stale.result.next.rerun_with || { answers: {} };
    check(eqList(stale.result.task_def.apply_prs, ['#50000']) && !('apply_prs' in next),
      `a pull request the Intake read into the old request is not made the caller's word by the rerun: ${JSON.stringify(next.apply_prs)}`);
    check(stale.result.status === 'needs_input' && stale.result.stopped_at === 'Triage'
      && ['model_path', 'client_script', 'workload', 'gpu_ids'].every((k) => next.answers[k] === null) && !('goal' in next.answers)
      && !('server_script' in next.answers) && next.goal === 'find the loss' && !/two GPUs/.test(next.request),
      `an earlier answer for what the task measured with is cleared too, and no other: ${JSON.stringify(next)}`);
    // The runner's merge (runtime/run.mjs): the arguments, rerun_with over them, the answers merged, and the user's answer.
    const merged = { ...answered, ...next, answers: { ...answered.answers, ...next.answers, model_path: '/models/deepseek' } };
    const second = await run(merged, { 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'the TP8 configuration',
      task_def: { ...ins.given, client_script: '/s/client_tp8.sh', gpu_ids: '0,1,2,3,4,5,6,7' } }) });
    const intake = (second.calls.find((c) => c.key === 'intake:define') || { ins: { given: {}, answers: {} } }).ins;
    const set = second.calls.find((c) => c.key === 'director:setup');
    check(eqList(Object.keys(intake.answers).sort(), ['goal', 'model_path'])
      && ['model_path', 'client_script', 'workload', 'gpu_ids'].every((k) => !(k in intake.given))
      && /DeepSeek-V4\.1, --tp-size 8/.test(intake.request) && !/two GPUs/.test(intake.request),
      `the run after it gives the Intake the problem's configuration and none of the old one: ${JSON.stringify(intake)}`);
    check(set && set.ins.model_path === '/models/deepseek' && set.ins.client_script === '/s/client_tp8.sh' && set.ins.gpu_ids === '0,1,2,3,4,5,6,7'
      && !set.ins.workload, `and is set up on the answer and on what the Intake derives for it: ${set && JSON.stringify([set.ins.model_path,
        set.ins.client_script, set.ins.gpu_ids, set.ins.workload])}`);
    check(intake.given.reported_on === 'DeepSeek-V4.1, --tp-size 8' && set && set.ins.reported_on === 'DeepSeek-V4.1, --tp-size 8'
      && second.result.task_def.reported_on === 'DeepSeek-V4.1, --tp-size 8',
      `Setup is told which configuration the task's problem is on, and the definition records it: ${set && set.ins.reported_on}`);
    // The script that compares a model's outputs is one model's too: a diffusion model's says nothing of another
    // model's. It goes with the rest, from the follow-up on another model and from the rerun after a mismatch.
    const compares = await run({ mode: 'issue', task: 'i', stop_after: 'Reproduce', output_script: '/s/outputs.sh' },
      triaged([{ problem: 'DeepSeek-V4.1 loses accuracy at TP8', model: 'DeepSeek-V4.1, --tp-size 8' }, others[1]]));
    const [farOut, nearOut] = compares.result.next.start;
    const wrongOut = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', output_script: '/s/outputs.sh' }, mismatch);
    check(!('output_script' in farOut.args) && nearOut.args.output_script === '/s/outputs.sh'
      && wrongOut.result.status === 'needs_input' && (wrongOut.result.next.rerun_with || {}).output_script === '',
      `the output comparison of one model is not taken to a problem on another: ${JSON.stringify([farOut.args.output_script,
        nearOut.args.output_script, (wrongOut.result.next.rerun_with || {}).output_script])}`);
    // So is the user's word on what the model is (text_model): said of one model, true or false, it is not taken
    // to a problem on another. And it is no input a task without a model pins: such a task is not asked about it.
    const wordy = await run({ mode: 'issue', task: 'i', stop_after: 'Reproduce', text_model: false, output_script: '/s/outputs.sh' },
      triaged([{ problem: 'DeepSeek-V4.1 loses accuracy at TP8', model: 'DeepSeek-V4.1, --tp-size 8' }, others[1]]));
    const [farWord, nearWord] = wordy.result.next.start;
    const wrongWords = [];
    for (const word of [false, true]) {
      const moved = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', text_model: word, output_script: '/s/outputs.sh' }, mismatch);
      wrongWords.push(moved.result.status === 'needs_input' && (moved.result.next.rerun_with || {}).text_model === '');
    }
    const wordOnly = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', text_model: true,
      stop_after: 'Reproduce' }, mismatch);
    check(!('text_model' in farWord.args) && nearWord.args.text_model === false && eqList(wrongWords, [true, true])
      && eqList((wordOnly.result.next.ask || []).map((q) => q.field), ['gpu_ids']),
      `the user's word on one model is not taken to a problem on another, and a task without a model is not asked about it: ${
        JSON.stringify([farWord.args.text_model, nearWord.args.text_model, wrongWords, (wordOnly.result.next.ask || []).map((q) => q.field)])}`);
    // A task that stops before its fix needs no model, and can still pin what does not fit the problem: two GPUs
    // for one at TP8. It stops before Reproduce all the same, and is asked for what it pins, not for a model it
    // has no use for (a reproduction that serves none, a distributed test).
    const pinned = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', gpu_ids: '0,1',
      stop_after: 'Reproduce' }, mismatch);
    const pinnedAgain = pinned.result.next.rerun_with || {};
    const pinnedAsk = pinned.result.next.ask || [];
    check(pinned.result.status === 'needs_input' && pinned.result.stopped_at === 'Triage' && !pinned.keys.includes('issue_triager:reproduce')
      && eqList(pinnedAsk.map((q) => q.field), ['gpu_ids']),
      `a run that stops at Reproduce without a model stops for the mismatch too, and is asked for what it pins: ${pinned.result.status} at ${
        pinned.result.stopped_at}, asks ${JSON.stringify(pinnedAsk.map((q) => q.field))}`);
    check(/the task is set up for another configuration \(its gpu_ids\): reproduced on that, the problem would not show/.test(pinnedAsk[0].why)
      && /^The task's gpu_ids \("0,1"\) is another configuration's\. What should it be for DeepSeek-V4\.1, --tp-size 8\?/.test(pinnedAsk[0].question)
      && /Give what that configuration needs in place of the task's gpu_ids, and run the task again/.test(pinned.result.next.say)
      && pinnedAgain.gpu_ids === '' && pinnedAgain.answers.gpu_ids === null && pinnedAgain.stop_after === 'Reproduce'
      && !('model_path' in pinnedAgain) && !('model_path' in pinnedAgain.answers),
      `it says what does not fit, and the rerun clears it and stops where the task said: ${pinnedAsk[0].question} | ${pinned.result.next.say} | ${
        JSON.stringify(pinnedAgain)}`);
    const both = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '/s/client_tp2.sh',
      gpu_ids: '0,1', stop_after: 'Reproduce' }, mismatch);
    check(eqList((both.result.next.ask || []).map((q) => q.field), ['client_script', 'gpu_ids'])
      && /in place of the task's client_script, gpu_ids/.test(both.result.next.say),
      `each input it pins is asked about: ${JSON.stringify((both.result.next.ask || []).map((q) => q.field))}`);
    // The rule is for the problem the run takes, whether or not another problem of the report would fit. A task
    // without a model that pins two GPUs takes the P0 at TP8, and stops for it; the P1 at TP2 is one of the others,
    // offered on this run's GPUs.
    const mixed = await run({ mode: 'issue', task: 'sglang#41299', model_path: '', client_script: '', gpu_ids: '0,1', stop_after: 'Reproduce' }, {
      'issue_triager:triage': () => ({ priority: 'P0', category: 'crash', action: 'reproduce', reason: 'the crash at TP8, the more urgent of two',
        model_mismatch: 'DeepSeek-V4.1, --tp-size 8', other_problems: [{ problem: 'GSM8K loses 4 points at TP2', priority: 'P1' }],
        triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) });
    const fits = (mixed.result.next.start || [])[0];
    check(mixed.result.status === 'needs_input' && mixed.result.stopped_at === 'Triage' && !mixed.keys.includes('issue_triager:reproduce')
      && eqList((mixed.result.next.ask || []).map((q) => q.field), ['gpu_ids']) && mixed.result.next.rerun_with.reported_on === 'DeepSeek-V4.1, --tp-size 8'
      && fits && fits.args.task === 'sglang#41299: GSM8K loses 4 points at TP2' && fits.args.gpu_ids === '0,1' && !('reported_on' in fits.args),
      `the problem taken is held against what the task pins although another would fit, and that other is offered on this run's GPUs: ${
        mixed.result.status} at ${mixed.result.stopped_at}, ${JSON.stringify(fits && fits.args)}`);
    // A difference in the workload alone puts a problem on another configuration too: the follow-up takes none of
    // this run's workload and client, which would measure another problem.
    const longer = await run({ mode: 'issue', task: 'i', stop_after: 'Reproduce', workload: '{"isl":8192,"osl":1024,"conc":64}' },
      triaged([{ problem: 'TTFT doubles at 32k input', model: 'DeepSeek-V4.1, --tp-size 8, 32k input' }]));
    const at32k = (longer.result.next.start || [])[0];
    check(at32k && ['workload', 'client_script', 'model_path'].every((k) => !(k in at32k.args))
      && at32k.args.reported_on === 'DeepSeek-V4.1, --tp-size 8, 32k input'
      && at32k.args.request.includes('The report puts this problem on DeepSeek-V4.1, --tp-size 8, 32k input:'),
      `a problem on another workload alone takes none of this run's workload and client: ${JSON.stringify(at32k && at32k.args)}`);
    // With the answer the run is set up for the problem, and reproduces it.
    const fitted = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', gpu_ids: '0,1',
      ...pinnedAgain, answers: { ...pinnedAgain.answers, gpu_ids: '0,1,2,3,4,5,6,7' } });
    const fittedSetup = fitted.calls.find((c) => c.key === 'director:setup');
    check(fitted.result.status === 'stopped' && fitted.result.stopped_at === 'Reproduce' && fitted.keys.includes('issue_triager:reproduce')
      && fittedSetup && fittedSetup.ins.gpu_ids === '0,1,2,3,4,5,6,7',
      `with the answer the run takes the GPUs the problem needs and reproduces it: ${fitted.result.status} at ${fitted.result.stopped_at}, ${
        fittedSetup && fittedSetup.ins.gpu_ids}`);
    // A task that names no model and pins nothing was set up by Setup alone, before the run knew which problem it
    // takes. The GPUs Setup chose are the run's all the same, and Reproduce may use no others: the run stops
    // there too, and asks for them, saying whose choice they were.
    const free = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', stop_after: 'Reproduce' }, mismatch);
    const freeAsk = free.result.next.ask || [];
    check(free.result.status === 'needs_input' && free.result.stopped_at === 'Triage' && !free.keys.includes('issue_triager:reproduce')
      && eqList(freeAsk.map((q) => q.field), ['gpu_ids'])
      && /^Which GPUs should the run use for DeepSeek-V4\.1, --tp-size 8 \(HIP numbers\)\? Setup chose 0,1 before the run knew which problem it takes\./.test(freeAsk[0].question)
      && /Setup set the run up before it was known \(GPUs 0,1\)/.test(freeAsk[0].why)
      && /Give what that configuration needs in place of the task's gpu_ids/.test(free.result.next.say),
      `a task that pins nothing is not reproduced on the GPUs Setup chose for another configuration: ${free.result.status} at ${
        free.result.stopped_at}, ${freeAsk[0] && freeAsk[0].question}`);
    const refit = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', stop_after: 'Reproduce',
      ...free.result.next.rerun_with, answers: { ...free.result.next.rerun_with.answers, gpu_ids: '0,1,2,3,4,5,6,7' } });
    const refitSetup = refit.calls.find((c) => c.key === 'director:setup');
    check(refit.result.status === 'stopped' && refit.result.stopped_at === 'Reproduce' && refitSetup && refitSetup.ins.gpu_ids === '0,1,2,3,4,5,6,7',
      `with the answer the next run is set up on the GPUs the problem needs: ${refit.result.status} at ${refit.result.stopped_at}`);
    // Left out, Setup chooses again, and this time it is told what for: the first run's Setup had no way to
    // know the configuration, and one that is told no more would take the same two GPUs again.
    const chooses = { 'director:setup': (ins) => ({ ...DEFAULTS['director:setup'](ins),
      gpu_ids: /--tp-size 8/.test(ins.reported_on || '') ? '0,1,2,3,4,5,6,7' : '0,1' }),
    'issue_triager:triage': (ins) => ({ priority: 'P1', category: 'wrong result', action: 'reproduce',
      ...(ins.gpu_ids === '0,1' ? { model_mismatch: 'DeepSeek-V4.1, --tp-size 8' } : {}), triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) };
    const unpinned = { mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', stop_after: 'Reproduce' };
    const firstRun = await run(unpinned, chooses);
    const leftOut = await run({ ...unpinned, ...firstRun.result.next.rerun_with }, chooses);
    const leftSetup = leftOut.calls.find((c) => c.key === 'director:setup');
    const firstSetup = firstRun.calls.find((c) => c.key === 'director:setup');
    check(firstRun.result.status === 'needs_input' && !firstSetup.ins.reported_on && firstRun.result.next.rerun_with.answers.gpu_ids === null
      && leftOut.result.status === 'stopped' && leftOut.result.stopped_at === 'Reproduce' && leftOut.keys.includes('issue_triager:reproduce')
      && leftSetup && leftSetup.ins.reported_on === 'DeepSeek-V4.1, --tp-size 8' && !leftSetup.ins.gpu_ids
      && (leftOut.calls.find((c) => c.key === 'issue_triager:reproduce') || { ins: {} }).ins.gpu_ids === '0,1,2,3,4,5,6,7',
      `a rerun that leaves the GPUs to Setup tells it the configuration, and is not set up on the same two again: ${leftOut.result.status} at ${
        leftOut.result.stopped_at}, Setup given ${leftSetup && JSON.stringify([leftSetup.ins.reported_on, leftSetup.ins.gpu_ids])}`);
    // An input the task gave as an object is shown as it was given, not as "[object Object]".
    const shaped = await run({ mode: 'issue', task: 'sglang#41299: the TP8 accuracy loss', model_path: '', client_script: '', stop_after: 'Reproduce',
      workload: { isl: 8192, osl: 1024, conc: 64 }, harness: { rounds: 3 } }, mismatch);
    const shapedAsk = shaped.result.next.ask || [];
    check(eqList(shapedAsk.map((q) => q.field), ['workload', 'harness'])
      && shapedAsk[0].question.startsWith('The task\'s workload ("{\\"isl\\":8192,\\"osl\\":1024,\\"conc\\":64}") is another configuration\'s.')
      && shapedAsk[1].question.startsWith('The task\'s harness ("{\\"rounds\\":3}") is another configuration\'s.')
      && shapedAsk.every((q) => !/\[object Object\]/.test(q.question)),
      `an input given as an object is shown as it was given: ${JSON.stringify(shapedAsk.map((q) => q.question))}`);
    // A run that stops at Triage has triaged, which is all it was asked: a mismatch stops nothing there.
    const bare = await run({ mode: 'issue', task: 'i', model_path: '', client_script: '', stop_after: 'Triage' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'wrong result', action: 'reproduce', model_mismatch: 'DeepSeek-V4.1',
        triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) });
    check(bare.result.status === 'stopped' && bare.result.stopped_at === 'Triage', `a triage without a model ends as it would: ${bare.result.status}`);
  }],
  ['issue: needs_info ends at triage with a reply draft', async () => {
    const r = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'needs_info', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
    });
    check(r.result.status === 'triaged' && r.result.stopped_at === 'Triage', `status ${r.result.status}`);
    check(!r.keys.includes('issue_triager:reply') && r.result.reply_draft_path === `${RUN}/reply.md`, 'the Triage draft is the reply');
    const u = (r.result.next.user || []).find((x) => x.includes('reply draft'));
    check(u && !u.startsWith('post the reply draft') && u.includes('ended at Triage'), `a draft no reviewer checked is not offered as is: ${u}`);
    const noRewrite = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:reply': () => null });
    const v = (noRewrite.result.next.user || []).find((x) => x.includes('reply draft'));
    check(!noRewrite.keys.includes('reviewer:reply') && v && !v.startsWith('post the reply draft')
      && v.includes('an earlier one or one rewritten halfway') && !v.includes('still be writing'),
      `a draft the rewrite returned nothing for is not offered as is: ${v}`);
    const slowRewrite = await run({ mode: 'issue', task: 'i', agent_timeout_ms: 100 }, { 'issue_triager:reply': async () => {
      await new Promise((r) => setTimeout(r, 400));
      return { reply_draft_path: `${RUN}/reply_draft.md` };
    } });
    const w = (slowRewrite.result.next.user || []).find((x) => x.includes('reply draft'));
    check(!slowRewrite.keys.includes('reviewer:reply') && w && w.includes('issue_triager:reply timed out and may still be writing it'),
      `nothing checks or posts a draft a timed-out rewrite may still be writing: ${w}`);
  }],
  ['issue: a fix whose change cannot be put into effect on this machine stops for a human, and is not investigated', async () => {
    // A version the fix pins does not install in this image: nothing was measured, and no change to the code repairs that.
    const cannot = { gate: 'issue_repro', failure_class: 'environment', blocking: true, evidence: 'aiter 0.1.12 cannot be installed in this image' };
    const r = await run({ mode: 'issue', task: 'i' }, {
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), all_pass: false, failures: [cannot] }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Verify', `the run stops at Verify: ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('investigator:investigate') && !r.keys.includes('perf_engineer:perf_eval') && !r.keys.includes('reviewer:review')
      && r.keys.filter((k) => k === 'verify_engineer:verify').length === 1, 'nothing is investigated, repaired, measured or reviewed after it');
    check(r.result.phases.some((p) => p.phase === 'Verify' && /issue_repro:environment/.test(p.summary)),
      `the run record names the gate and its class: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Verify'))}`);
    check(/could not be put into effect on this machine \(issue_repro\): aiter 0\.1\.12 cannot be installed/.test(r.result.next.say),
      `the user is told what could not be done: ${r.result.next.say}`);
    // Any other blocking failure is investigated as before, and one of that class that does not block stops nothing.
    const usual = await run({ mode: 'issue', task: 'i' }, {
      'verify_engineer:verify': (ins, n) => (n === 1
        ? { ...DEFAULTS['verify_engineer:verify'](), all_pass: false, failures: [{ gate: 'G0', failure_class: 'crash', blocking: true }] }
        : DEFAULTS['verify_engineer:verify']()),
    });
    check(usual.keys.includes('investigator:investigate'), 'another class of failure goes to the investigator as before');
    const mild = await run({ mode: 'issue', task: 'i' }, {
      'verify_engineer:verify': () => ({ ...DEFAULTS['verify_engineer:verify'](), all_pass: false, failures: [{ ...cannot, gate: 'G3', blocking: false }] }),
    });
    check(mild.result.status === 'ready_for_review', `a report-only item of that class stops nothing: ${mild.result.status}`);
  }],
  ['issue: close_fixed that no longer reproduces', async () => {
    const r = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P2', category: 'crash', action: 'close_fixed', triage_path: `${RUN}/t.md` }),
      'issue_triager:reproduce': (ins) => ({ reproduced: false, repro_cmd: 'bash repro.sh', evidence: `expect_fixed=${ins.expect_fixed}; clean 3/3` }),
    });
    check(r.result.status === 'fixed_on_main', `status ${r.result.status}`);
  }],
  ['issue: the reporter\'s code fails and main passes: fixed on main, not "not reproduced"', async () => {
    const onReporter = { 'issue_triager:reproduce': () => ({ reproduced: false, reproduced_on_reporter: true, repro_cmd: 'bash repro.sh',
      evidence: 'reporter commit 3/3 crash; main 6/6 pass' }) };
    const r = await run({ mode: 'issue', task: 'i' }, onReporter);
    check(r.result.status === 'fixed_on_main' && r.result.stopped_at === 'Reproduce', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('investigator:diagnose') && !r.keys.includes('ci_guardian:bisect_fix'), 'no diagnosis, no bisect unless asked');
    const neither = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:reproduce': () => ({ reproduced: false, repro_cmd: 'bash repro.sh', evidence: 'main 6/6 pass; reporter image not run' }),
    });
    check(neither.result.status === 'not_reproduced', `without a reporter result: ${neither.result.status}`);

    const bis = await run({ mode: 'issue', task: 'i', bisect_fixed: true }, {
      ...onReporter,
      'ci_guardian:bisect_fix': (ins) => ({ fix_commit: 'abc1234 (#44302)', confirmed: ins.repro_cmd === 'bash repro.sh',
        evidence: 'fails at parent 3/3, passes at fix 3/3' }),
    });
    check(bis.result.status === 'fixed_on_main' && bis.result.fixed_by === 'abc1234 (#44302)', `bisect: ${bis.result.status} ${bis.result.fixed_by}`);
    check(bis.phases.indexOf('Bisect') === bis.phases.indexOf('Reproduce') + 1 && !bis.phases.includes('Diagnose')
      && bis.phases[bis.phases.length - 1] === 'Report', `phases ${bis.phases}`);
    const rep = bis.calls.find((c) => c.key === 'director:report');
    check(rep && rep.ins.fixed_by === 'abc1234 (#44302)', 'the report names the fix');
    const unconfirmed = await run({ mode: 'issue', task: 'i', bisect_fixed: 'true' }, {
      ...onReporter, 'ci_guardian:bisect_fix': () => ({ fix_commit: 'abc1234', confirmed: false }),
    });
    check(unconfirmed.result.status === 'fixed_on_main' && !unconfirmed.result.fixed_by
      && unconfirmed.result.phases.some((p) => p.phase === 'Bisect' && p.verdict === 'fail'), 'an unconfirmed bisect names nothing');
    const stopped = await run({ mode: 'issue', task: 'i', bisect_fixed: true, stop_after: 'Reproduce' }, onReporter);
    check(stopped.result.status === 'fixed_on_main' && !stopped.keys.includes('ci_guardian:bisect_fix'),
      `stop_after=Reproduce runs no bisect: ${stopped.result.status}`);
  }],
  ['issue: an existing fix PR that does not pass verification gets its comment, and the run then fixes the failure itself', async () => {
    const existing = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872'],
      triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) };
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const pass = () => DEFAULTS['verify_engineer:verify']();
    // A round that failed says that it left nothing running: the rollback of the pull request waits for that word.
    const failing = (gate, extra) => ({ ...pass(), all_pass: false, left_running: '',
      failures: [{ gate, blocking: true, evidence: 'fails 3 of 3 with the PR applied', ...extra }] });
    const packages = (r) => r.calls.filter((c) => c.key === 'implementer:implement').map((c) => `${c.ins.work_package.id}:${c.ins.work_package.kind || 'framework'}`);
    const comment = (r) => r.calls.find((c) => c.key === 'pr_engineer:comment');
    const fellBack = (r, at) => !!comment(r) && comment(r).ins.failed_at === at && comment(r).ins.existing_pr_result.prs === '#40872'
      && r.calls.some((c) => c.key === 'implementer:rollback' && c.ins.work_package.id === 'ALL')
      && r.keys.indexOf('investigator:diagnose') > r.keys.indexOf('pr_engineer:comment');

    // The reproduction still fails with the pull request applied, and the investigator can say what it lacks.
    const r = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()) });
    check(r.result.status === 'ready_for_review' && fellBack(r, 'Verify'), `the comment is drafted, the PR taken off the branch, and the run diagnoses: ${ended(r)}`);
    check(eqList(packages(r), ['WP1:apply_pr', 'WP1:framework']),
      `nothing is repaired on top of the pull request (the investigator's FIX1 is not implemented), and the run's own fix follows: ${packages(r)}`);
    check(eqList(r.phases, ['Setup', 'Triage', 'Reproduce', 'Implement', 'Verify', 'Investigate', 'Diagnose', 'Implement', 'Verify', 'Performance', 'Review',
      'PR', 'Reply', 'Report']), `phases ${r.phases}`);
    const res = r.result.existing_pr_result;
    check(res.prs === '#40872' && res.failed_at === 'Verify' && /issue_repro.*race in hook/.test(res.why) && res.comment_path === `${RUN}/pr_comment.md`,
      `the result says which pull request, where it failed and why, and where its comment is: ${JSON.stringify(res)}`);
    check(r.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'existing_fix_failed' && p.summary.startsWith('#40872 did not pass verification: ')),
      'and so does the run record');
    check(r.result.next.user.some((u) => u.startsWith('post the comment on #40872')) && r.result.next.user.some((u) => /push/.test(u)),
      `the user has a comment to post there and the run's own pull request to push: ${JSON.stringify(r.result.next.user)}`);
    const own = r.calls.filter((c) => c.key === 'verify_engineer:verify')[1];
    check(eqList(own.ins.verified_work_packages.map((d) => d.commit), ['c_WP1']) && own.ins.extra_gates[0].gate === 'issue_repro',
      `the run's own fix is verified alone, with the same reproduction as its gate: ${JSON.stringify(own.ins.verified_work_packages)}`);
    for (const key of ['investigator:diagnose', 'pr_engineer:pr', 'issue_triager:reply', 'director:report']) {
      const c = r.calls.filter((x) => x.key === key).pop();
      check(c && c.ins.existing_pr_result && c.ins.existing_pr_result.prs === '#40872', `${key} knows that #40872 was verified first and did not pass`);
    }

    // After the fall-back the branch holds the run's own fix: the PR phase is given no pull request to write a
    // verification comment for, and the result gives the push, with the link to add to the earlier comment.
    const ownPr = r.calls.filter((c) => c.key === 'pr_engineer:pr').pop();
    check(ownPr && !ownPr.ins.existing_prs && !r.result.pr.comment_for
      && r.result.next.user.some((u) => u.startsWith('post the comment on #40872') && u.endsWith("once the run's own pull request is open, add its link to that comment")),
      `the run's own pull request is prepared as any fix's: ${JSON.stringify([ownPr && ownPr.ins.existing_prs, r.result.pr.comment_for, r.result.next.user])}`);

    // The pull request is verified as it is. The implementer is told so for its package, and for none of the run's own.
    const toldOnly = r.calls.filter((c) => c.key === 'implementer:implement').map((c) => !!c.ins.verify_only);
    check(eqList(toldOnly, [true, false]), `only the pull request's package is applied verify-only: ${JSON.stringify(toldOnly)}`);

    // Every way it can fail to pass, and each is the pull request's: it does not apply, its own tests, its accuracy, its speed.
    const blocked = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'implementer:implement': (ins) => (ins.work_package.kind === 'apply_pr'
        ? { wp: 'WP1', status: 'blocked', conflicts: ['python/sglang/a.py'], notes: 'main rewrote the function it patches' }
        : DEFAULTS['implementer:implement'](ins)) });
    check(blocked.result.status === 'ready_for_review' && fellBack(blocked, 'Implement')
      && /it no longer applies to the base: conflicts in python\/sglang\/a\.py \(main rewrote the function it patches\)/.test(comment(blocked).ins.failure),
      `a pull request that no longer applies: ${ended(blocked)}`);
    // Its own tests fail: that is its result. No round repairs it, as a round would a package of the run's own.
    const red = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'test_engineer:unit': (ins) => (ins.work_package.kind === 'apply_pr'
        ? { wp: 'WP1', unit_pass: false, feature_off_unchanged: true, fails_without_change: null, left_running: '', incomplete: '', failed_in: 'pr',
          failure_summary: "test_dcp_tp8 fails with the PR applied: AssertionError at step 3", evidence: `${RUN}/logs/unit_WP1.log` }
        : DEFAULTS['test_engineer:unit'](ins)) });
    const applyRounds = red.calls.filter((c) => c.key === 'implementer:implement' && c.ins.work_package.kind === 'apply_pr').length;
    check(red.result.status === 'ready_for_review' && fellBack(red, 'Implement') && applyRounds === 1
      && /test_dcp_tp8 fails with the PR applied/.test(red.result.existing_pr_result.why),
      `one whose own tests fail is not repaired in a second round (${applyRounds} round): ${ended(red)}`);
    const lossy = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('G2') : pass()),
      'investigator:investigate': () => ({ verdict: 'inconclusive', attributed: true,
        summary: 'gsm8k 0.84 against 0.89 on the base, three runs each; no mechanism found' }) });
    check(lossy.result.status === 'ready_for_review' && fellBack(lossy, 'Verify') && /G2: gsm8k 0\.84/.test(lossy.result.existing_pr_result.why),
      `one that loses accuracy against a baseline that ran to its end, which the investigator cannot explain: ${ended(lossy)}`);
    const slow = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'perf_engineer:perf_eval': (ins, n) => ({ ...DEFAULTS['perf_engineer:perf_eval'](), claim_reproduced: n > 1 }) });
    check(slow.result.status === 'ready_for_review' && fellBack(slow, 'Performance')
      && comment(slow).ins.failure === "on the task's client it is slower than the baseline beyond the noise band (+22%)",
      `one that is slower than the base: ${ended(slow)}, ${comment(slow) && comment(slow).ins.failure}`);
    // A guard workload that is slower is measured too: the headline number holding does not hide it.
    const guard = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'perf_engineer:perf_eval': (ins, n) => ({ ...DEFAULTS['perf_engineer:perf_eval'](), guards_ok: n > 1 }) });
    check(guard.result.status === 'ready_for_review' && fellBack(guard, 'Performance')
      && comment(guard).ins.failure === 'on a guard workload it is slower than the baseline beyond the noise band (+22%)',
      `one that is slower on a guard workload: ${ended(guard)}, ${comment(guard) && comment(guard).ins.failure}`);
    // The reason names every check that failed, and none that did not or was never judged: the comment for the
    // pull request is written from it.
    const measuredAs = async (args, first, more = {}) => {
      const x = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], ...args }, { ...existing, ...more,
        'perf_engineer:perf_eval': (ins, n) => (n === 1 ? { ...DEFAULTS['perf_engineer:perf_eval'](), summary: '', ...first }
          : DEFAULTS['perf_engineer:perf_eval']()) });
      return { x, why: comment(x) ? comment(x).ins.failure : '(no comment)' };
    };
    const heldOut = await measuredAs({ held_out: true }, { held_out_ok: false });
    check(fellBack(heldOut.x, 'Performance') && heldOut.why === 'the result does not hold at the held-out operating point',
      `a result that holds on the task's client and not at the held-out point is said as that, not as a missed number: ${heldOut.why}`);
    const allThree = await measuredAs({ held_out: true }, { claim_reproduced: false, held_out_ok: false, guards_ok: false });
    check(fellBack(allThree.x, 'Performance') && allThree.why === "on the task's client it is slower than the baseline beyond the noise band; "
      + 'the result does not hold at the held-out operating point; on a guard workload it is slower than the baseline beyond the noise band',
      `the held-out point is named whenever it failed, with the task's client or without: ${allThree.why}`);
    const two = await measuredAs({}, { claim_reproduced: false, guards_ok: false, summary: 'c64 -6%, guard c8 -9%' });
    check(fellBack(two.x, 'Performance') && two.why === "on the task's client it is slower than the baseline beyond the noise band; "
      + 'on a guard workload it is slower than the baseline beyond the noise band (c64 -6%, guard c8 -9%)',
      `two checks that failed are both named: ${two.why}`);
    const noBase = await measuredAs({}, { claim_reproduced: false, guards_ok: false, no_baseline: 'the base does not start on this configuration' });
    check(fellBack(noBase.x, 'Performance') && noBase.why === 'on a guard workload it is slower than the baseline beyond the noise band',
      `a number that had no baseline to be judged against is not said to have failed: ${noBase.why}`);
    const unjudged = await measuredAs({}, { claim_reproduced: false, no_baseline: 'the base does not start on this configuration' });
    check(unjudged.x.result.status === 'ready_for_review' && !comment(unjudged.x), `and alone it fails nothing: ${ended(unjudged.x)}`);
    const number = await measuredAs({}, { claim_reproduced: false }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'performance', action: 'push_existing_pr', existing_prs: ['#40872'],
        triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
      'issue_triager:reproduce': () => ({ reproduced: true, repro_cmd: 'bash repro.sh', perf_claim: 'decode tok/s back to 2400 at c32', evidence: '1900 tok/s' }) });
    check(fellBack(number.x, 'Performance')
      && number.why === "on the task's client the number it must restore did not come back (decode tok/s back to 2400 at c32)",
      `for a performance problem the reason is the number that did not come back: ${number.why}`);
    const stillThere = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-9', title: 'the base fails the same way' }, summary: 'as on the base' }) });
    check(stillThere.result.status === 'ready_for_review' && fellBack(stillThere, 'Verify') && !(stillThere.result.known_issues || []).length,
      `one with which the reproduction fails as on the base does not fix, and that is no known issue: ${ended(stillThere)}`);

    // What does not show the failure to be the pull request's decides nothing against it: no comment, no fix of the
    // run's own, and a human reads what the run has.
    const undecided = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': () => failing('G3'),
      'investigator:investigate': () => ({ verdict: 'inconclusive', summary: 'the baseline control was interrupted at hour 9; nothing to compare with' }) });
    check(undecided.result.status === 'blocked' && undecided.result.stopped_at === 'Verify' && !comment(undecided)
      && !undecided.keys.includes('investigator:diagnose') && !undecided.result.existing_pr_result,
      `an inconclusive comparison with the baseline is not the pull request's failure: ${ended(undecided)}`);
    for (const [what, answer] of [
      ['blocked for a decision that is a human\'s', { wp: 'WP1', status: 'blocked', notes: 'the PR needs aiter 0.1.12, which the image does not have' }],
      ['reported done without a commit', { wp: 'WP1', status: 'done', commit: '' }],
      ['not answered', null]]) {
      const unknown = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], max_fix_rounds: 0 }, { ...existing,
        'implementer:implement': (ins) => (ins.work_package.kind === 'apply_pr' ? answer : DEFAULTS['implementer:implement'](ins)) });
      check(unknown.result.status === 'blocked' && unknown.result.stopped_at === 'Implement' && !comment(unknown)
        && !unknown.keys.includes('investigator:diagnose') && !unknown.result.existing_pr_result,
        `a package ${what} proves nothing against the pull request: ${ended(unknown)}`);
    }
    // What a gate started and could not stop still holds the worktree and the GPUs: nothing is rolled back or
    // fixed next to it, for someone else's pull request or for a package of the run's own.
    const stuck = { wp: 'WP1', unit_pass: false, feature_off_unchanged: null, fails_without_change: null, incomplete: '',
      failure_summary: 'the server of the smoke did not stop', left_running: 'the smoke server, pid 4242, on GPU 0-7', evidence: `${RUN}/logs/unit_WP1.log` };
    for (const [whose, answers] of [['the pull request\'s', existing], ['the run\'s own', {}]]) {
      const leftOn = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...answers, 'test_engineer:unit': () => stuck });
      check(leftOn.result.status === 'blocked' && leftOn.result.stopped_at === 'Implement' && !comment(leftOn)
        && !leftOn.calls.some((c) => c.key === 'implementer:rollback')
        && leftOn.calls.filter((c) => c.key === 'implementer:implement').length === 1
        && leftOn.result.attention.some((a) => /could not stop what it started \(the smoke server, pid 4242/.test(a.issue)),
        `a gate of ${whose} package that could not stop what it started stops the run, with no rollback and no further round: ${ended(leftOn)}`);
    }

    // Every unit answer says what the gate could not stop, the empty string when it left nothing. One that leaves
    // it out is no answer: the gate goes to the call that finishes it, and where that one is silent too, the
    // package is held, with no fix round and no rollback next to what may still run.
    const silentUnit = { wp: 'WP1', unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', incomplete: '',
      failed_in: 'pr', failure_summary: 'test_dcp_tp8 fails', evidence: `${RUN}/logs/unit_WP1.log` };
    for (const [whose, answers] of [['the pull request\'s', existing], ['the run\'s own', {}]]) {
      const unsaid = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...answers, 'test_engineer:unit': () => silentUnit });
      check(unsaid.result.status === 'blocked' && unsaid.result.stopped_at === 'Implement' && !comment(unsaid)
        && unsaid.calls.filter((c) => c.key === 'test_engineer:unit').length === 2 && !unsaid.calls.some((c) => c.key === 'implementer:rollback')
        && unsaid.calls.filter((c) => c.key === 'implementer:implement').length === 1,
        `a failed gate of ${whose} package that does not say whether it cleaned up is held, not repaired or rolled back: ${ended(unsaid)}, ${
          unsaid.calls.filter((c) => c.key === 'test_engineer:unit').length} unit calls`);
      // The call that finishes the gate can still say it, and the gate is then judged as it stands.
      const saidLater = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], max_fix_rounds: 0 }, { ...answers,
        'test_engineer:unit': (ins, n) => (n === 1 ? silentUnit : { ...silentUnit, left_running: '' }) });
      check(saidLater.calls.some((c) => c.key === 'implementer:rollback') && saidLater.result.attention.every((a) => !/could not stop/.test(a.issue)),
        `said by the call that finishes the gate, a failure is a failure as before (${whose}): ${ended(saidLater)}`);
    }
    // What an answer could not stop is looked at before the call that would finish the gate starts next to it,
    // and before that call's answer takes its place.
    let finishing = 0;
    const both2 = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { 'test_engineer:unit': (ins, n) => {
      if (n > 1) finishing += 1;
      return { wp: 'WP1', unit_pass: false, feature_off_unchanged: null, fails_without_change: null, evidence: `${RUN}/logs/unit_WP1.log`,
        incomplete: 'the feature-off suite still runs: driver pid 4242', left_running: 'the smoke server, pid 5151, on GPU 0-7' };
    } });
    check(both2.result.status === 'blocked' && both2.result.stopped_at === 'Implement' && finishing === 0
      && both2.result.attention.some((a) => /could not stop what it started \(the smoke server, pid 5151/.test(a.issue)),
      `a gate that is unfinished and could not stop a process is held before a finishing call starts: ${ended(both2)}, ${finishing} finishing call(s)`);
    const laterLeft = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { 'test_engineer:unit': (ins, n) => (n === 1
      ? { wp: 'WP1', unit_pass: false, feature_off_unchanged: null, fails_without_change: null, left_running: '', incomplete: 'run 3 still going' }
      : { wp: 'WP1', unit_pass: true, feature_off_unchanged: true, fails_without_change: 'parent', incomplete: '',
        left_running: 'the driver of run 3, pid 4242' }) });
    check(laterLeft.result.status === 'blocked' && laterLeft.result.stopped_at === 'Implement'
      && laterLeft.result.attention.some((a) => /could not stop what it started \(the driver of run 3/.test(a.issue)),
      `the call that finishes a gate is held to the same: ${ended(laterLeft)}`);

    // A Verify round says the same of itself. One that failed and could not stop its server is followed by no
    // investigation, repair or rollback, for someone else's pull request or for a fix of the run's own.
    for (const [whose, answers] of [['the pull request', existing], ['the run\'s own fix', {}]]) {
      const stuckRound = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...answers,
        'verify_engineer:verify': () => ({ ...failing('issue_repro'), left_running: 'the fix arm\'s server, pid 6262, on GPU 0-7' }) });
      check(stuckRound.result.status === 'blocked' && stuckRound.result.stopped_at === 'Verify' && !comment(stuckRound)
        && !stuckRound.keys.includes('investigator:investigate') && !stuckRound.calls.some((c) => c.key === 'implementer:rollback')
        && stuckRound.result.attention.some((a) => /Verify round 0 could not stop what it started \(the fix arm's server, pid 6262/.test(a.issue)),
        `a failed round of ${whose} that could not stop what it started is not investigated or rolled back: ${ended(stuckRound)}`);
    }
    // A round that passed goes on: the measurement after it checks the GPUs itself, and the result keeps the warning.
    const passedLeft = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': () => ({ ...pass(), left_running: 'a client of G2, pid 7373' }) });
    check(passedLeft.result.status === 'ready_for_review' && passedLeft.result.attention.some((a) => /pid 7373/.test(a.issue)),
      `a round that passed and left something running goes on, and says so: ${ended(passedLeft)}`);
    // A failed round that does not say whether it cleaned up is not taken for one that did. Before anything works
    // on these GPUs again, the verify engineer stops what the run left there and checks them, as before every
    // round; then the failure is handled like any other.
    const silentFail = () => ({ ...pass(), all_pass: false, failures: [{ gate: 'issue_repro', blocking: true, evidence: 'fails 3 of 3' }] });
    const unsaidRound = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': (ins, n) => (n === 1 ? silentFail() : pass()) });
    const confirm = unsaidRound.calls.findIndex((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'after 0');
    check(unsaidRound.result.status === 'ready_for_review' && fellBack(unsaidRound, 'Verify') && confirm > 0
      && confirm < unsaidRound.keys.indexOf('investigator:investigate') && confirm < unsaidRound.keys.indexOf('pr_engineer:comment'),
      `a failed round that does not say whether it cleaned up is followed by a check of the GPUs before the investigation: ${ended(unsaidRound)}, ${confirm}`);
    const saidRound = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()) });
    check(!saidRound.calls.some((c) => c.key === 'verify_engineer:gpus' && String(c.ins.round).startsWith('after')),
      'a round that says it left nothing is taken at its word');
    // Where that check gives no answer either, nothing is investigated, repaired or rolled back: for someone
    // else's pull request, and for a fix of the run's own.
    for (const [whose, answers] of [['the pull request', existing], ['the run\'s own fix', {}]]) {
      const unknown = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...answers, 'verify_engineer:verify': () => silentFail(),
        'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after') ? null : { in_use: '' }) });
      check(unknown.result.status === 'blocked' && unknown.result.stopped_at === 'Verify' && !comment(unknown)
        && !unknown.keys.includes('investigator:investigate') && !unknown.calls.some((c) => c.key === 'implementer:rollback')
        && unknown.result.attention.some((a) => /did not say whether what it started has stopped \(left_running\), and the check after it gave no answer/.test(a.issue)),
        `where the GPUs cannot be checked after such a round of ${whose}, nothing is investigated or rolled back: ${ended(unknown)}`);
    }
    // What is not known to have stopped is the whole run's to know: no lead is confirmed on these GPUs either.
    const lead = { title: 'tokenizer test fails on main', observed: '3/3 KeyError', reproduce: 'pytest test_tokenizer.py' };
    const withLead = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], confirm_leads: true }, { 'verify_engineer:verify': () => silentFail(),
      'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after') ? null : { in_use: '' }),
      'implementer:implement': (ins) => ({ ...DEFAULTS['implementer:implement'](ins), leads: [lead] }) });
    const sp = withLead.calls.find((c) => c.key === 'issue_triager:spinoff');
    check(sp && sp.ins.confirm_leads === false
      && (sp.ins.confirm_skipped || []).some((x) => /Verify round 0 did not say whether what it started has stopped/.test(x)),
      `no lead is confirmed on GPUs such a round may still hold: ${JSON.stringify(sp && [sp.ins.confirm_leads, sp.ins.confirm_skipped])}`);
    // A round that reports a pass and is refused all the same is no accepted round either: one that finds a model
    // that answers no text questions where the task names no script, one that left the script's comparison out.
    for (const [what, task] of [['finds a model that answers no text questions, with no script named', { mode: 'issue', task: 'i' }],
      ['left the comparison of the task\'s script out', { mode: 'issue', task: 'i', output_script: '/s/outputs.sh' }]]) {
      const refusedPass = await run({ ...task, confirm_leads: true }, {
        'verify_engineer:verify': () => ({ ...pass(), text_model: false, server_code_changed: true, gates: { issue_repro: 'pass' } }),
        'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after') ? null : { in_use: '' }),
        'implementer:implement': (ins) => ({ ...DEFAULTS['implementer:implement'](ins), leads: [lead] }) });
      const sp2 = refusedPass.calls.find((c) => c.key === 'issue_triager:spinoff');
      check(refusedPass.result.status === 'blocked' && refusedPass.result.stopped_at === 'Verify'
        && refusedPass.calls.filter((c) => c.key === 'verify_engineer:gpus' && c.ins.round === 'after 0').length === 1
        && sp2 && sp2.ins.confirm_leads === false
        && (sp2.ins.confirm_skipped || []).some((x) => /Verify round 0 did not say whether what it started has stopped/.test(x)),
        `a round that reports a pass and ${what} is refused, and asked the same before a lead is confirmed: ${ended(refusedPass)}, ${
          JSON.stringify(sp2 && [sp2.ins.confirm_leads, sp2.ins.confirm_skipped])}`);
    }
    // What the check finds decides. A GPU that was idle before the round and is in use after it is one the round
    // still holds, and nothing is investigated next to it; one another job used before the round too is warned
    // of, as before every round.
    const heldAfter = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': () => silentFail(),
      'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after')
        ? { in_use: 'GPU 3: VRAM 71%, GPU 0%, pids 9191', in_use_gpus: ['3'], left_running: '' } : { in_use: '' }) });
    check(heldAfter.result.status === 'blocked' && heldAfter.result.stopped_at === 'Verify' && !comment(heldAfter)
      && !heldAfter.keys.includes('investigator:investigate') && !heldAfter.calls.some((c) => c.key === 'implementer:rollback')
      && heldAfter.result.attention.some((a) => /GPU 3, not in use before it, is in use after it \(GPU 3: VRAM 71%/.test(a.issue)),
      `a GPU idle before such a round and in use after it is one the round still holds: ${ended(heldAfter)}`);
    // The GPUs are compared by their numbers, which the check gives as a list: words are not parsed for them.
    // Another job on one of them before the round excuses that one, and no other: a server the round left on a GPU
    // that was idle is still found, however the words put it. A list that does not name every GPU in use excuses
    // nothing, and neither does an idle GPU: a driver or a suite that holds none is what the check could not stop,
    // which it says in every answer.
    const busyBefore = 'GPU 0: VRAM 12%, GPU 40%, pids 777';
    const unnamed = /the check after it does not name every GPU in use by its number/;
    for (const [what, after, said] of [
      ['a GPU that was idle before it, next to one another job used',
        { in_use: `${busyBefore}; GPU 1: VRAM 71%, GPU 0%, pids 9191`, in_use_gpus: ['0', '1'], left_running: '' },
        /GPU 1, not in use before it, is in use after it \(GPU 0: VRAM 12%, GPU 40%, pids 777; GPU 1: VRAM 71%/],
      ['such a GPU that the words name another way', { in_use: `${busyBefore}; GPU 1 busy, pid 9191`, in_use_gpus: [0, 1], left_running: '' },
        /GPU 1, not in use before it, is in use after it \(GPU 0: VRAM 12%, GPU 40%, pids 777; GPU 1 busy, pid 9191\)/],
      ['GPUs in use that the list does not give', { in_use: 'two of the cards are busy', in_use_gpus: [], left_running: '' }, unnamed],
      ['a GPU the words name and the list leaves out', { in_use: `${busyBefore}; GPU 1: VRAM 71%, GPU 0%, pids 9191`, in_use_gpus: ['0'], left_running: '' },
        unnamed],
      ['a GPU the list names by no number', { in_use: busyBefore, in_use_gpus: ['0', 'the second card'], left_running: '' }, unnamed],
      ['a process that holds no GPU', { in_use: busyBefore, in_use_gpus: ['0'], left_running: 'the G2 client driver, pid 5151: its log is missing' },
        /the check after it could not stop the G2 client driver, pid 5151: its log is missing/],
      ['no list of the GPUs in use', { in_use: busyBefore, left_running: '' }, /the check after it gave no answer/],
      ['no word on what the check could not stop', { in_use: '', in_use_gpus: [] }, /the check after it gave no answer/]]) {
      const kept = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': () => silentFail(),
        'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after') ? after : { in_use: busyBefore }) });
      check(kept.result.status === 'blocked' && kept.result.stopped_at === 'Verify' && !comment(kept)
        && !kept.keys.includes('investigator:investigate') && !kept.calls.some((c) => c.key === 'implementer:rollback')
        && kept.result.attention.some((a) => said.test(a.issue)),
        `after such a round, ${what} holds the run: ${ended(kept)}, ${JSON.stringify(kept.result.attention.map((a) => a.issue.slice(0, 160)))}`);
    }
    const sharedGpu = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': (ins, n) => (n === 1 ? silentFail() : pass()),
      'verify_engineer:gpus': () => ({ in_use: 'GPU 3: VRAM 12%, GPU 40%, pids 777', in_use_gpus: ['3'], left_running: '' }) });
    check(sharedGpu.result.status === 'ready_for_review' && fellBack(sharedGpu, 'Verify')
      && sharedGpu.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'warning'
        && /another job uses a pinned GPU after round 0, as before it: GPU 3: VRAM 12%/.test(p.summary)),
      `a GPU another job used before the round too is warned of, and the run goes on: ${ended(sharedGpu)}`);
    // A round that asks for more time is run again at once, on the same GPUs. One that does not say whether it
    // left anything running is asked first, by the same check, and is not run again where that confirms nothing.
    const wantsTime = (more) => (ins, n) => (n === 1 ? { ...pass(), all_pass: false, failures: [], needs_min: 200, ...more } : pass());
    const verifyCalls = (r) => r.calls.filter((c) => c.key.startsWith('verify_engineer:')).map((c) => `${c.key.split(':')[1]} ${c.ins.round}`);
    const unsaidTime = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': wantsTime({}) });
    check(unsaidTime.result.status === 'ready_for_review' && eqList(verifyCalls(unsaidTime).slice(0, 4), ['gpus 0', 'verify 0', 'gpus after 0', 'verify 0']),
      `a round that asks for more time without saying what it left is checked before it runs again: ${ended(unsaidTime)}, ${verifyCalls(unsaidTime)}`);
    const saidTime = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': wantsTime({ left_running: '' }) });
    check(saidTime.result.status === 'ready_for_review' && eqList(verifyCalls(saidTime).slice(0, 3), ['gpus 0', 'verify 0', 'verify 0']),
      `one that says it left nothing runs again at once: ${ended(saidTime)}, ${verifyCalls(saidTime)}`);
    const heldTime = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': wantsTime({}),
      'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after')
        ? { in_use: '', in_use_gpus: [], left_running: 'the fix arm\'s server, pid 6262' } : { in_use: '' }) });
    const heldWhy = (heldTime.result.phases.filter((p) => p.phase === 'Verify').pop() || {}).summary || '';
    check(heldTime.result.status === 'blocked' && heldTime.result.stopped_at === 'Verify' && !comment(heldTime)
      && eqList(verifyCalls(heldTime), ['gpus 0', 'verify 0', 'gpus after 0']) && !heldTime.keys.includes('investigator:investigate')
      && /the round needs 200 min more and is not run again: Verify round 0 did not say whether what it started has stopped \(left_running\), and the check after it could not stop the fix arm's server, pid 6262/.test(heldWhy),
      `and is not run again next to what the check could not stop: ${ended(heldTime)}, ${verifyCalls(heldTime)}, ${heldWhy}`);
    // Such a round is unfinished whatever its failures say. With only failures that do not block it would count
    // as passed, and go on to Performance with gates it never ran: it is not run again, and it is not accepted.
    const known = [{ gate: 'G3', blocking: false, summary: 'known issue KI-9' }];
    for (const [what, answer, gpus, said] of [
      ['could not stop a server', { left_running: 'the base arm\'s server, pid 8484' }, {},
        /the round needs 200 min more and is not run again: it could not stop what it started \(the base arm's server, pid 8484\)/],
      ['does not say what it left, where the check could not stop it', {},
        { 'verify_engineer:gpus': (ins) => (String(ins.round).startsWith('after')
          ? { in_use: '', in_use_gpus: [], left_running: 'the fix arm\'s server, pid 6262' } : { in_use: '' }) },
        /the round needs 200 min more and is not run again: Verify round 0 did not say whether what it started has stopped/]]) {
      const partly = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...gpus,
        'verify_engineer:verify': () => ({ ...pass(), all_pass: false, failures: known, needs_min: 200, ...answer }) });
      const partlyWhy = (partly.result.phases.filter((p) => p.phase === 'Verify').pop() || {}).summary || '';
      check(partly.result.status === 'blocked' && partly.result.stopped_at === 'Verify' && !partly.keys.includes('perf_engineer:perf_eval')
        && partly.calls.filter((c) => c.key === 'verify_engineer:verify').length === 1 && said.test(partlyWhy),
        `a round that needs more time, has only failures that do not block and ${what} is not taken for one that passed: ${ended(partly)}, ${partlyWhy}`);
    }
    // A round that asks for more time and could not stop what it started is not run again next to it.
    let rounds = 0;
    const moreTime = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': () => {
      rounds += 1;
      return { ...pass(), all_pass: false, failures: [], needs_min: 400, left_running: 'the base arm\'s server, pid 8484' };
    } });
    check(moreTime.result.status === 'blocked' && moreTime.result.stopped_at === 'Verify' && rounds === 1
      && moreTime.result.attention.some((a) => /could not stop what it started \(the base arm's server, pid 8484\)/.test(a.issue)),
      `a round that needs more time and left a server running is not asked again next to it: ${ended(moreTime)}, ${rounds} round(s)`);

    // What is not the pull request's stops the run as for any fix: nothing is decided against it.
    const shared = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('G0') : pass()),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', known_issue: { id: 'KI-8', title: 'a module test' }, summary: 'on the base too' }) });
    check(shared.result.status === 'ready_for_review' && !comment(shared) && !shared.keys.includes('investigator:diagnose')
      && shared.result.known_issues.some((k) => k.id === 'KI-8'), `a failure the baseline shares is a known issue, and the pull request passes: ${ended(shared)}`);
    const busy = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'perf_engineer:perf_eval': () => ({ ...DEFAULTS['perf_engineer:perf_eval'](), claim_reproduced: false, not_run: 'GPU 1: VRAM 40%, pids 777' }) });
    check(busy.result.status === 'blocked' && busy.result.stopped_at === 'Performance' && !comment(busy) && !busy.keys.includes('investigator:diagnose'),
      `a measurement that was not run decides nothing against it: ${ended(busy)}`);
    const unset = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': () => failing('issue_repro', { failure_class: 'environment', evidence: 'aiter 0.1.12 cannot be installed in this image' }) });
    check(unset.result.status === 'blocked' && unset.result.stopped_at === 'Verify' && !comment(unset),
      `nor does a change that could not be put into effect here: ${ended(unset)}`);
    const held = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'test_engineer:unit': () => null });
    check(held.result.status === 'blocked' && held.result.stopped_at === 'Implement' && !comment(held)
      && !held.calls.some((c) => c.key === 'implementer:rollback'), `a gate without a result may still be running: nothing is rolled back: ${ended(held)}`);

    // A call that timed out is not cancelled. The rollback of the package that failed may still be resetting the
    // branch: the comment is drafted, and then nothing more is started next to it, neither a second rollback,
    // which the first could undo the run's own fix after, nor a diagnosis.
    const redUnit = (ins) => (ins.work_package.kind === 'apply_pr'
      ? { wp: 'WP1', unit_pass: false, feature_off_unchanged: true, fails_without_change: null, left_running: '', incomplete: '', failed_in: 'pr',
        failure_summary: 'test_dcp_tp8 fails with the PR applied', evidence: `${RUN}/logs/unit_WP1.log` }
      : DEFAULTS['test_engineer:unit'](ins));
    // A failure of the pull request leaves it on the branch until the comment for it is drafted, which reads the
    // branch: the package is not rolled back first, and the one rollback is that of the whole task, afterwards.
    const order = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'test_engineer:unit': redUnit });
    const rollbacks = order.calls.filter((c) => c.key === 'implementer:rollback');
    check(order.result.status === 'ready_for_review' && rollbacks.length === 1 && rollbacks[0].ins.work_package.id === 'ALL'
      && order.keys.indexOf('pr_engineer:comment') < order.keys.indexOf('implementer:rollback'),
      `the pull request is still on the branch when its comment is drafted: ${ended(order)}, rollbacks ${rollbacks.map((c) => c.ins.work_package.id)}`);
    // A test of the pull request that cannot fail is no failure of the fix. The implementer hears of it in the next
    // round, still told to leave the author's commits as they are, and adds a test of its own that can fail: the
    // pull request goes on to Verify, and no comment says that it failed.
    const vacuous = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'test_engineer:unit': (ins, n) => (n === 1
      ? { ...DEFAULTS['test_engineer:unit'](ins, n), fails_without_change: 'no', failure_summary: 'test_dcp_tp8 passes on the parent commit too' }
      : DEFAULTS['test_engineer:unit'](ins, n)) });
    const again = vacuous.calls.filter((c) => c.key === 'implementer:implement')[1];
    check(vacuous.result.status === 'ready_for_review' && !comment(vacuous) && !vacuous.keys.includes('implementer:rollback')
      && again && again.ins.verify_only === true && again.ins.round === 1 && /the unit test cannot fail/.test(again.ins.feedback)
      && eqList(packages(vacuous), ['WP1:apply_pr', 'WP1:apply_pr']),
      `a test of the pull request that cannot fail is answered with a test of the run's own, not with a comment: ${ended(vacuous)}, ${
        again && again.ins.feedback}`);
    const racing = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], agent_timeout_ms: 100 }, { ...existing, 'test_engineer:unit': redUnit,
      'pr_engineer:comment': async () => {
        await new Promise((resolve) => setTimeout(resolve, 400));
        return { comment_path: `${RUN}/pr_comment.md`, summary: 'late' };
      } });
    check(racing.result.status === 'blocked' && racing.result.stopped_at === 'Implement'
      && !racing.calls.some((c) => c.key === 'implementer:rollback') && !racing.keys.includes('investigator:diagnose')
      && racing.result.phases.some((p) => p.phase === 'Implement' && p.verdict === 'fail'
        && /no fix of the run's own is started next to what may still be running: pr_engineer:comment timed out/.test(p.summary)),
      `a call that timed out may still be at work on the branch: nothing is rolled back or fixed next to it (${ended(racing)}, ${
        racing.calls.filter((c) => c.key === 'implementer:rollback').length} rollback)`);
    const lost = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], agent_timeout_ms: 100 }, { ...existing, 'test_engineer:unit': redUnit,
      'implementer:rollback': async (ins) => {
        await new Promise((resolve) => setTimeout(resolve, 400));
        return { wp: ins.work_package.id, reset_to: 'base', clean: true };
      } });
    check(lost.result.status === 'blocked' && lost.result.stopped_at === 'Implement' && !!comment(lost)
      && lost.calls.filter((c) => c.key === 'implementer:rollback').length === 1 && !lost.keys.includes('investigator:diagnose')
      && lost.result.next.user.some((u) => u.startsWith('post the comment on #40872') && !/add its link/.test(u)),
      `a rollback that timed out leaves the run there, with the comment and no second rollback: ${ended(lost)}`);

    // A stop named for the phase the pull request failed in holds: the comment is drafted, the branch is back at
    // the base, and no fix of the run's own starts past the phase the operator named.
    for (const [stop, answers] of [
      ['Implement', { 'test_engineer:unit': redUnit }],
      ['Verify', { 'verify_engineer:verify': () => failing('issue_repro') }],
      ['Performance', { 'perf_engineer:perf_eval': () => ({ ...DEFAULTS['perf_engineer:perf_eval'](), claim_reproduced: false }) }]]) {
      const halted = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], stop_after: stop }, { ...existing, ...answers });
      check(halted.result.status === 'stopped' && halted.result.stopped_at === stop && !!comment(halted)
        && halted.calls.some((c) => c.key === 'implementer:rollback' && c.ins.work_package.id === 'ALL')
        && !halted.keys.includes('investigator:diagnose') && packages(halted).length === 1
        && halted.result.next.user.some((u) => u.startsWith('post the comment on #40872')),
        `stop_after=${stop} holds where the pull request failed there: no fix of the run's own starts (${ended(halted)}, ${packages(halted)})`);
    }
    const laterStop = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], stop_after: 'Review' }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()) });
    check(laterStop.result.status === 'stopped' && laterStop.result.stopped_at === 'Review' && fellBack(laterStop, 'Verify')
      && eqList(packages(laterStop), ['WP1:apply_pr', 'WP1:framework']),
      `a stop named for a later phase lets the run's own fix reach it: ${ended(laterStop)}`);

    // The priority is the one the problem has without a usable fix PR: a default-configuration failure was P1 only
    // because one was open, and only a P0 gets a workaround here for a defect that is a component's.
    const inAiter = { verdict: 'fix_needed', root_cause: 'aiter: the fused MoE kernel reads past the last block', component: 'aiter',
      component_issue_path: `${RUN}/component_issue.md`, summary: '--disable-aiter-moe avoids the path',
      work_packages: [{ id: 'FIX1', goal: 'the reference path for the shapes that fail, HIP-only', kind: 'framework', files: ['python/sglang/a.py'], test: 't', depends_on: [] }] };
    const downgraded = (without) => ({ 'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr',
      existing_prs: ['#40872'], triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md`, ...(without ? { priority_without_pr: without } : {}) }),
    'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()), 'investigator:diagnose': () => inAiter });
    const raised = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, downgraded('P0'));
    check(raised.result.status === 'ready_for_review' && raised.result.priority === 'P0' && eqList(packages(raised), ['WP1:apply_pr', 'FIX1:framework'])
      && raised.result.phases.some((p) => p.verdict === 'priority' && p.summary === 'P1 while #40872 was open, P0 without a usable one: the run goes on as P0')
      && raised.calls.find((c) => c.key === 'investigator:diagnose').ins.priority === 'P0',
      `a failure that was P1 only for its open fix PR is P0 once that PR has failed, and gets its workaround: ${ended(raised)}, ${raised.result.priority}`);
    // The triage's priority holds while another pull request it lists as a fix is open: a second candidate of this
    // repository, which this run did not verify, or a component's own, which the run cannot apply. One that is
    // not open is none, and neither is a pull request the task names that the triage does not find to fix the
    // problem (fixes: false): it was looked up, and nothing more.
    const alsoListed = (more) => { const d = downgraded('P0'); return { ...d, 'issue_triager:triage': () => ({ ...d['issue_triager:triage'](), existing_prs: ['#40872', ...more] }) }; };
    const aiterFix = { pr: 'ROCm/aiter#812', repo: 'ROCm/aiter', author: 'bob', association: 'MEMBER', head: '8120001', state: 'open' };
    for (const [what, more, priority] of [
      ['another candidate of this repository is open', ['#40901'], 'P1'],
      ['a fix is open in the component', [aiterFix], 'P1'],
      ["the component's pull request has merged", [{ ...aiterFix, state: 'merged' }], 'P0'],
      ["the component's open pull request is only what the task names, and no fix by the triage's reading", [{ ...aiterFix, fixes: false }], 'P0'],
      ["the other open one of this repository is only what the task names", [{ pr: '#40901', state: 'open', fixes: false }], 'P0'],
      // The pull request that failed, listed a second time, is no other fix: by its number alone, or with its repository.
      ['the triage lists the pull request that failed twice', ['#40872'], 'P0'],
      ['the triage lists it again with its repository', [{ pr: '#40872', repo: 'sgl-project/sglang', state: 'open' }], 'P0'],
    ]) {
      const left = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, alsoListed(more));
      check(left.result.priority === priority && fellBack(left, 'Verify') && left.result.status === (priority === 'P0' ? 'ready_for_review' : 'diagnosed'),
        `after the pull request failed, where ${what}, the problem is ${priority}: ${left.result.priority}, ${ended(left)}`);
    }
    for (const without of ['P1', '', undefined]) {
      const kept = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, downgraded(without));
      check(kept.result.status === 'diagnosed' && kept.result.priority === 'P1' && !kept.result.phases.some((p) => p.verdict === 'priority'),
        `one that is P1 without the pull request too (${JSON.stringify(without)}) stays P1: ${ended(kept)}`);
    }
    const passedPr = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'issue_triager:triage': () => ({ priority: 'P1', category: 'crash',
      action: 'push_existing_pr', existing_prs: ['#40872'], priority_without_pr: 'P0', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }) });
    check(passedPr.result.status === 'ready_for_review' && passedPr.result.priority === 'P1', `and a pull request that passes leaves the priority as triaged: ${passedPr.result.priority}`);

    // The branch has to be back at the base before a fix of the run's own starts on it.
    const dirty = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': () => failing('issue_repro'), 'implementer:rollback': () => ({ wp: 'ALL', reset_to: 'base', clean: false }) });
    check(dirty.result.status === 'blocked' && dirty.result.stopped_at === 'Verify' && !dirty.keys.includes('investigator:diagnose')
      && !!comment(dirty) && dirty.result.next.user.some((u) => u.startsWith('post the comment on #40872'))
      && dirty.result.attention.some((a) => /left the worktree unclean/.test(a.issue)),
      `a branch that is not clean stops the run, with the comment drafted all the same: ${ended(dirty)}`);
    // A clean worktree is not yet the task's base: the run's own fix starts only on the commit Setup made the
    // branch on. A rollback that stopped elsewhere, or a base Setup did not return, ends the run with the comment.
    for (const [what, answers, said] of [
      ['stopped at another commit', { 'implementer:rollback': () => ({ wp: 'ALL', reset_to: 'c0ffee12', clean: true }) }, /rolled back to c0ffee12, not to the task's base \(base0f1e2d3c\)/],
      ['named no commit', { 'implementer:rollback': () => ({ wp: 'ALL', reset_to: '', clean: true }) }, /rolled back to a commit the rollback did not name/],
      ['could not be checked, since Setup returned no base', { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), base_commit: '' }) },
        /not to the task's base \(which Setup did not return\)/]]) {
      const astray = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': () => failing('issue_repro'), ...answers });
      check(astray.result.status === 'blocked' && astray.result.stopped_at === 'Verify' && !!comment(astray) && !astray.keys.includes('investigator:diagnose')
        && astray.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'fail' && said.test(p.summary))
        && astray.result.attention.some((a) => /check the branch before anything is built on it/.test(a.issue))
        && astray.result.next.user.some((u) => u.startsWith('post the comment on #40872')),
        `a rollback that ${what} starts no fix of the run's own, and the comment stays: ${ended(astray)}, ${
          JSON.stringify(astray.result.phases.filter((p) => p.phase === 'Verify' && p.verdict === 'fail').map((p) => p.summary))}`);
    }
    // The same commit under a shorter or a longer name, in whatever letters, is the base.
    for (const name of ['base', 'BASE0F1', 'base0f1e2d3c4b5a6978']) {
      const named = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()),
        'implementer:rollback': () => ({ wp: 'ALL', reset_to: name, clean: true }) });
      check(named.result.status === 'ready_for_review' && fellBack(named, 'Verify'), `the base named ${name} is the base: ${ended(named)}`);
    }

    // What the comment phase says besides the path stays with the result: what the comment says, and what the leak
    // scan found on the pull request's own branch, which a clean comment does not clear.
    const scanned = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()),
      'pr_engineer:comment': () => ({ comment_path: `${RUN}/pr_comment.md`, summary: 'the reproduction still fails 3 of 3 with the PR applied',
        branch_findings: 'its second commit adds a path under /home to a test config' }) });
    const kept = scanned.result.existing_pr_result;
    const reported = scanned.calls.filter((c) => c.key === 'director:report').pop();
    check(kept.branch_findings === 'its second commit adds a path under /home to a test config'
      && kept.comment_summary === 'the reproduction still fails 3 of 3 with the PR applied'
      && scanned.result.phases.some((p) => p.verdict === 'warning' && /the leak scan found on the branch of #40872, which the comment for it does not clear/.test(p.summary))
      && reported && reported.ins.existing_pr_result.branch_findings === kept.branch_findings,
      `what the leak scan found on the pull request's branch reaches the result, the run record and the report: ${JSON.stringify(kept)}`);
    check(!r.result.existing_pr_result.branch_findings && r.result.existing_pr_result.comment_summary === 'applied to main, the reproduction still fails 3 of 3',
      `and a scan that found nothing there leaves nothing: ${JSON.stringify(r.result.existing_pr_result)}`);

    // What the run adds on top of the pull request is the run's own: a test the implementer wrote where the pull
    // request brought none. Its failure is not the pull request's: the next round repairs it, and no comment is drafted.
    const ownTest = (failedIn) => (ins, n) => (ins.work_package.kind === 'apply_pr' && n === 1
      ? { wp: 'WP1', unit_pass: false, feature_off_unchanged: true, fails_without_change: null, left_running: '', incomplete: '',
        ...(failedIn ? { failed_in: failedIn } : {}), failure_summary: 'the added test passes a bad fixture argument; the PR\'s own tests pass' }
      : { ...DEFAULTS['test_engineer:unit'](ins, n) });
    const mended = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'test_engineer:unit': ownTest('additions') });
    const mendRounds = mended.calls.filter((c) => c.key === 'implementer:implement');
    check(mended.result.status === 'ready_for_review' && !comment(mended) && !mended.keys.includes('investigator:diagnose')
      && mendRounds.length === 2 && mendRounds.every((c) => c.ins.verify_only === true) && /bad fixture argument/.test(mendRounds[1].ins.feedback)
      && !mended.calls.some((c) => c.key === 'implementer:rollback'),
      `a failure in the test the run added is repaired in the next round, and is not the pull request's: ${ended(mended)}, ${mendRounds.length} rounds`);
    const neverMended = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'], max_fix_rounds: 1 }, { ...existing,
      'test_engineer:unit': (ins, n) => ownTest('additions')(ins, 1) });
    check(neverMended.result.status === 'blocked' && neverMended.result.stopped_at === 'Implement' && !comment(neverMended)
      && !neverMended.result.existing_pr_result && neverMended.calls.filter((c) => c.key === 'implementer:implement').length === 2,
      `one the run cannot repair stops the run for a human, with no comment against the pull request: ${ended(neverMended)}`);
    const whose = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, 'test_engineer:unit': ownTest('') });
    check(whose.result.status === 'blocked' && whose.result.stopped_at === 'Implement' && !comment(whose)
      && whose.calls.filter((c) => c.key === 'implementer:implement').length === 1
      && whose.result.phases.some((p) => p.phase === 'Implement' && /does not say whether what failed is the pull request's or what the run added to it/.test(p.summary)),
      `a gate that does not say whose failure it is decides nothing against the pull request: ${ended(whose)}`);

    // The same holds later. What the review asks for is added on top as the run's own, and Verify runs again: a
    // failure the investigator places in those additions is repaired there, and one it does not is still the pull
    // request's, answered with the comment and a fix of the run's own, never with a repair on the author's commits.
    const asked = { 'reviewer:review': (ins, n) => (n === 1
      ? { verdict: 'changes_requested', findings: [{ severity: 'major', where: 'test_x.py', issue: 'no test for the failure' }],
        work_packages: [WP('R1', { kind: 'test' })], review_path: `${RUN}/review.md`, summary: 'one major' }
      : DEFAULTS['reviewer:review']()) };
    const later = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...asked,
      'verify_engineer:verify': (ins, n) => (n === 2 ? failing('issue_repro') : pass()) });
    check(later.result.status === 'ready_for_review' && fellBack(later, 'Verify')
      && eqList(packages(later), ['WP1:apply_pr', 'R1:test', 'WP1:framework']),
      `a failure of the pull request found after a review addition is the pull request's: no repair on top, the comment, and the run's own fix (${
        packages(later)}): ${ended(later)}`);
    const inAdded = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...asked,
      'verify_engineer:verify': (ins, n) => (n === 2 ? failing('G0') : pass()),
      'investigator:investigate': () => ({ verdict: 'fix_needed', in_additions: true, work_packages: [WP('FIX1')], summary: 'the added test leaves a server flag set' }) });
    check(inAdded.result.status === 'ready_for_review' && !comment(inAdded) && !inAdded.keys.includes('investigator:diagnose')
      && eqList(packages(inAdded), ['WP1:apply_pr', 'R1:test', 'FIX1:framework']),
      `a failure in what the run added is repaired there, and the pull request stays verified (${packages(inAdded)}): ${ended(inAdded)}`);
    // The PR phase's own round goes the same way.
    const prAsked = { 'pr_engineer:pr': (ins, n) => (n === 1
      ? { ...DEFAULTS['pr_engineer:pr'](), lint_pass: false, work_packages: [WP('P1', { kind: 'test' })] } : DEFAULTS['pr_engineer:pr']()) };
    const atPr = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...prAsked,
      'verify_engineer:verify': (ins, n) => (n === 2 ? failing('issue_repro') : pass()) });
    check(atPr.result.status === 'ready_for_review' && fellBack(atPr, 'Verify') && eqList(packages(atPr), ['WP1:apply_pr', 'P1:test', 'WP1:framework']),
      `and after a package the PR phase asked for (${packages(atPr)}): ${ended(atPr)}`);
    // What the PR phase prepared from the branch that was discarded is not the run's output: a run that then ends
    // without a fix of its own reports no pull request.
    const discarded = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...prAsked,
      'verify_engineer:verify': (ins, n) => (n === 2 ? failing('issue_repro') : pass()),
      'investigator:diagnose': () => ({ verdict: 'inconclusive', root_cause: 'not found' }) });
    check(discarded.result.status === 'diagnosed' && fellBack(discarded, 'Verify') && !discarded.result.pr
      && !discarded.result.next.user.some((u) => /git push|^push /.test(u)),
      `a pull request prepared before the fall-back is not reported as the run's: ${ended(discarded)}, ${JSON.stringify(discarded.result.pr)}`);
    // The unit gate of such an addition is held to the same: a regression test that shows a defect of the pull
    // request itself is the pull request's failure, and anything else is the run's to repair. The implementer and
    // the test engineer are told what the package is added to.
    const addedGate = (failedIn) => (ins, n) => (ins.work_package.id === 'R1' && n === 2
      ? { wp: 'R1', unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '',
        ...(failedIn ? { failed_in: failedIn } : {}), failure_summary: 'the new test fails on the second request: the PR resets the cache once' }
      : DEFAULTS['test_engineer:unit'](ins, n));
    const exposed = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...asked, 'test_engineer:unit': addedGate('pr') });
    const told = (r, key, id) => r.calls.filter((c) => c.key === key && c.ins.work_package.id === id).map((c) => c.ins.added_to);
    check(exposed.result.status === 'ready_for_review' && fellBack(exposed, 'Implement')
      && eqList(packages(exposed), ['WP1:apply_pr', 'R1:test', 'WP1:framework'])
      && /the PR resets the cache once/.test(exposed.result.existing_pr_result.why)
      && exposed.calls.filter((c) => c.key === 'implementer:rollback').length === 1,
      `a defect of the pull request that an added test shows is the pull request's: the comment, and the run's own fix (${packages(exposed)}): ${
        ended(exposed)}`);
    check(eqList(told(exposed, 'implementer:implement', 'R1'), ['#40872']) && eqList(told(exposed, 'test_engineer:unit', 'R1'), ['#40872'])
      && told(exposed, 'implementer:implement', 'WP1').every((x) => x === undefined),
      `the roles are told that the package is added to the pull request: ${JSON.stringify([told(exposed, 'implementer:implement', 'R1'),
        told(exposed, 'test_engineer:unit', 'R1'), told(exposed, 'implementer:implement', 'WP1')])}`);
    for (const failedIn of ['additions', '']) {
      const ownGate = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...asked, 'test_engineer:unit': addedGate(failedIn) });
      check(ownGate.result.status === 'ready_for_review' && !comment(ownGate) && eqList(packages(ownGate), ['WP1:apply_pr', 'R1:test', 'R1:test']),
        `a failure of the addition itself (failed_in ${JSON.stringify(failedIn)}) is repaired in the next round, and the pull request stays verified: ${
          packages(ownGate)}`);
    }
    // So is the gate of a repair that an investigation plans for the additions. A defect of the pull request that
    // it shows failed in Implement: the fall-back is recorded there, and a stop the operator moved to Implement
    // during the repair holds there, with no diagnosis for a fix of the run's own.
    let investigated = false;
    const repairShows = { ...existing, ...asked,
      'verify_engineer:verify': (ins, n) => (n === 2 ? failing('G0') : pass()),
      'investigator:investigate': () => {
        investigated = true;
        return { verdict: 'fix_needed', in_additions: true, work_packages: [WP('FIX1')], summary: 'the added test leaves a server flag set' };
      },
      'test_engineer:unit': (ins, n) => (ins.work_package.id === 'FIX1'
        ? { wp: 'FIX1', unit_pass: false, feature_off_unchanged: true, fails_without_change: 'parent', left_running: '', incomplete: '', failed_in: 'pr',
          failure_summary: 'with the flag cleared, the PR\'s own cache test fails' }
        : DEFAULTS['test_engineer:unit'](ins, n)) };
    const fromRepair = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, repairShows);
    check(fromRepair.result.status === 'ready_for_review' && fellBack(fromRepair, 'Implement')
      && fromRepair.result.existing_pr_result.failed_at === 'Implement' && /the PR's own cache test fails/.test(fromRepair.result.existing_pr_result.why)
      && eqList(packages(fromRepair), ['WP1:apply_pr', 'R1:test', 'FIX1:framework', 'WP1:framework']),
      `a defect of the pull request that a repair's gate shows is recorded where it failed, in Implement: ${ended(fromRepair)}, ${
        JSON.stringify(fromRepair.result.existing_pr_result && fromRepair.result.existing_pr_result.failed_at)}, ${packages(fromRepair)}`);
    investigated = false;
    const stopMoved = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, repairShows, { control: () => (investigated ? { stop_after: 'Implement' } : {}) });
    check(stopMoved.result.status === 'stopped' && stopMoved.result.stopped_at === 'Implement' && !!comment(stopMoved)
      && !stopMoved.keys.includes('investigator:diagnose') && eqList(packages(stopMoved), ['WP1:apply_pr', 'R1:test', 'FIX1:framework']),
      `a stop moved to Implement during that repair holds there, with the comment and no fix of the run's own: ${ended(stopMoved)}, ${
        packages(stopMoved)}`);
    // The reproduction fails again after an addition, as on the base, and the investigator places that in the
    // addition: the pull request is not blamed, and with no repair to make a human decides.
    const reintroduced = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing, ...asked,
      'verify_engineer:verify': (ins, n) => (n === 2 ? failing('issue_repro') : pass()),
      'investigator:investigate': () => ({ verdict: 'baseline_bug', in_additions: true, summary: 'the added fixture turns the fix off' }) });
    check(reintroduced.result.status === 'blocked' && reintroduced.result.stopped_at === 'Verify' && !comment(reintroduced)
      && !reintroduced.result.existing_pr_result && !(reintroduced.result.known_issues || []).length,
      `a failure of the fix's own gate that the investigator places in an addition is not the pull request's: ${ended(reintroduced)}`);

    // The comment is the pull request's due, but a run without one still fixes the failure.
    const mute = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()), 'pr_engineer:comment': () => null });
    check(mute.result.status === 'ready_for_review' && mute.keys.includes('investigator:diagnose') && !mute.result.existing_pr_result.comment_path
      && !mute.result.next.user.some((u) => u.startsWith('post the comment on'))
      && mute.result.phases.some((p) => p.verdict === 'warning' && /no comment was drafted for #40872/.test(p.summary)),
      `without a comment the run goes on, and says that none was drafted: ${ended(mute)}`);
    // Whatever comes of the run's own fix, the comment stays the user's to post.
    const noFix = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { ...existing,
      'verify_engineer:verify': () => failing('issue_repro'),
      'investigator:diagnose': () => ({ verdict: 'inconclusive', root_cause: 'not found' }) });
    check(noFix.result.status === 'diagnosed' && noFix.result.next.user.some((u) => u.startsWith('post the comment on #40872')),
      `a run that finds no fix of its own still has the comment for the pull request: ${ended(noFix)}`);

    // A pull request that passes is verified as before, and a fix of the run's own that fails is repaired as before.
    const fine = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, existing);
    check(fine.result.status === 'ready_for_review' && !comment(fine) && !fine.keys.includes('investigator:diagnose') && !fine.result.existing_pr_result
      && eqList(packages(fine), ['WP1:apply_pr']), `one that passes: ${ended(fine)}`);
    const ours = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, { 'verify_engineer:verify': (ins, n) => (n === 1 ? failing('issue_repro') : pass()) });
    check(ours.result.status === 'ready_for_review' && !comment(ours) && eqList(packages(ours), ['WP1:framework', 'FIX1:framework']),
      `the run's own fix is repaired by what the investigator plans, as before: ${packages(ours)}`);
  }],
  ['issue: an open fix PR is verified only on the user\'s word, as for a CI failure, and the run asks before the reproduction', async () => {
    // Verifying a pull request runs its author's code on this machine, next to the keys the agents hold: an issue
    // goes by the same word as a CI failure (apply_prs). The triage's action is no such word.
    const triage = (prs, more = {}) => ({ 'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr',
      existing_prs: prs, triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md`, ...more }) });
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const applied = (r) => (r.calls.find((c) => c.key === 'implementer:implement') || { ins: {} }).ins.work_package || {};
    const notes = (r, at) => r.result.phases.filter((ph) => ph.phase === at && ph.verdict === 'existing_fix').map((ph) => ph.summary);
    const theirs = { pr: '#40872', repo: 'sgl-project/sglang', author: 'mallory', association: 'CONTRIBUTOR', head: 'def5678', state: 'open' };
    const other = { pr: '#40901', repo: 'sgl-project/sglang', author: 'alice', association: 'MEMBER', head: 'abc1234', state: 'open' };

    // No word: the run stops after Triage and asks, before anything is reproduced and before any code that is not
    // on main runs. The question names each pull request, with what the triage gave of its author.
    for (const [how, prs, who] of [['by its number', ['#40872'], '#40872'], ['as Classify gives one', [theirs], '#40872 by mallory (contributor)']]) {
      const asked = await run({ mode: 'issue', task: 'i' }, triage(prs));
      const q = ((asked.result.next || {}).ask || [])[0] || {};
      check(asked.result.status === 'needs_input' && asked.result.stopped_at === 'Triage' && !asked.keys.includes('issue_triager:reproduce')
        && !asked.keys.includes('implementer:implement') && q.field === 'apply_prs' && eqList(q.options, ['#40872', 'none'])
        && q.question.startsWith(`${who}: open, and said to fix this failure.`),
        `a pull request the triage gives ${how} is asked about before the reproduction: ${ended(asked)}, ${JSON.stringify(q)}`);
      check(/^The run stopped after Triage, before it ran any code that is not on main: /.test(asked.result.next.say)
        && asked.result.next.rerun_with.apply_prs === '' && asked.result.next.rerun_with.answers.apply_prs === null,
        `and the result says how to answer: ${JSON.stringify(asked.result.next)}`);
    }
    // The same pull request listed twice is asked about once.
    const twice = await run({ mode: 'issue', task: 'i' }, triage(['#40872', '#40872', theirs]));
    const tq = ((twice.result.next || {}).ask || [])[0] || {};
    check(twice.result.status === 'needs_input' && eqList(tq.options || [], ['#40872', 'none'])
      && (tq.question || '').startsWith('#40872 by mallory (contributor): open, and said to fix this failure.'),
      `a pull request listed twice is one candidate, with what the fuller entry says of it: ${JSON.stringify(tq.options)}, ${tq.question}`);
    // The two entries are read together. A number alone lets the run take the pull request for open and for a fix;
    // an entry that says it is closed, or no fix, says so of the same pull request, in whichever order they come:
    // it is not applied, it is not put to the user as a fix, and it keeps no priority as one.
    for (const [order, prs] of [['the number first', ['#40872', { ...theirs, state: 'closed', fixes: false }]],
      ['the fuller entry first', [{ ...theirs, state: 'closed', fixes: false }, '#40872']]]) {
      const shut2 = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage(prs, { priority_without_pr: 'P0' }));
      check(shut2.result.status === 'ready_for_review' && applied(shut2).kind !== 'apply_pr' && shut2.result.priority === 'P0'
        && notes(shut2, 'Reproduce').includes('named for verification, and not applied: #40872: it is closed'),
        `a pull request one entry gives as closed is not applied on the number alone (${order}): ${ended(shut2)}, ${shut2.result.priority}, ${
          JSON.stringify(notes(shut2, 'Reproduce'))}`);
    }
    const lookup2 = await run({ mode: 'issue', task: 'i' }, triage(['#40872', { ...theirs, fixes: false }]));
    const l2 = ((lookup2.result.next || {}).ask || [])[0] || {};
    check(eqList(l2.options || [], ['#40872', 'none']) && /named by the task, and not found to fix this failure by the triage/.test(l2.question || '')
      && !/said to fix/.test(l2.question || ''),
      `and one an entry gives as no fix is not asked about as a fix on the number alone: ${l2.question}`);
    const fuller = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage(['#40872', theirs]));
    check(applied(fuller).goal.startsWith('apply the existing fix #40872 at def5678 ') && applied(fuller).repo === 'sgl-project/sglang',
      `and it is applied at the commit and from the repository that entry gives: ${JSON.stringify(applied(fuller))}`);
    // The triage returns what the task names as well, whether or not it fixes the problem. One it does not find to
    // fix it is not put to the user as a fix: the question, the record and the note of what was verified say what
    // the triage found, since the user decides on them whether that author's code runs here.
    const noFix = { ...theirs, fixes: false };
    const notAFix = 'named by the task, and not found to fix this failure by the triage';
    const askedNoFix = await run({ mode: 'issue', task: 'i', request: 'the crash at TP8; someone opened 40872 for it' },
      { 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read', task_def: { ...ins.given, mode: 'issue', task: 'i', apply_prs: ['#40872'] } }),
        ...triage([noFix]) });
    const nq = ((askedNoFix.result.next || {}).ask || [])[0] || {};
    check(askedNoFix.result.status === 'needs_input' && (nq.question || '').startsWith(`#40872 by mallory (contributor): open, ${notAFix}. Verifying a pull request runs`)
      && !/said to fix/.test(nq.question)
      && askedNoFix.result.phases.some((ph) => ph.verdict === 'needs_input'
        && ph.summary.startsWith('#40872 by mallory (contributor): open, named by the task, and not found to fix this problem by the triage. Verifying it runs')),
      `a pull request the triage does not find to fix the problem is not asked about as a fix: ${nq.question}`);
    const mixed = await run({ mode: 'issue', task: 'i' }, triage([other, noFix]));
    const mq = ((mixed.result.next || {}).ask || [])[0] || {};
    check((mq.question || '').startsWith(`#40901 by alice (member), #40872 by mallory (contributor): open. #40901: said to fix this failure. #40872: ${notAFix}. Verifying`),
      `where one is a fix and one is not, the question says which: ${mq.question}`);
    const verifiedNoFix = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage([noFix]));
    check(verifiedNoFix.result.status === 'ready_for_review' && applied(verifiedNoFix).kind === 'apply_pr'
      && notes(verifiedNoFix, 'Reproduce').some((t) => t.startsWith('#40872 by mallory (contributor): open, named by the task, and not found to fix this problem by the '
        + "triage; verified in place of a fix of the run's own")),
      `verified on the user's word, it is recorded as what the triage found it to be: ${JSON.stringify(notes(verifiedNoFix, 'Reproduce'))}`);
    // The word, as the field or as the answer: the pull request is applied, at the commit the triage gave where it gave one.
    for (const [how, args] of [['the field', { apply_prs: ['#40872'] }], ['the answer', { answers: { apply_prs: '#40872' } }]]) {
      const yes = await run({ mode: 'issue', task: 'i', ...args }, triage([theirs, other]));
      check(yes.result.status === 'ready_for_review' && applied(yes).kind === 'apply_pr'
        && applied(yes).goal.startsWith('apply the existing fix #40872 at def5678 ') && eqList(yes.result.pr.comment_for, ['#40872'])
        && notes(yes, 'Reproduce').some((t) => t.startsWith('#40872 by mallory (contributor): open, and said to fix this problem; verified in place')
          && t.endsWith('Not verified in this run, which takes one: #40901')),
        `named by ${how}, it is verified, and the other is named: ${ended(yes)}, ${JSON.stringify(notes(yes, 'Reproduce'))}`);
    }
    // The repository the triage places the pull request in goes with its package: the implementer fetches by the
    // number from origin, and has to find origin to be that repository first. One that finds another applies
    // nothing, and the run stops for a human: that is no failure of the pull request, and nothing is written to it.
    const placed = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage([theirs]));
    const bare = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage(['#40872']));
    check(applied(placed).repo === 'sgl-project/sglang' && !('repo' in applied(bare)),
      `the package names the repository its pull request is in, where the triage gave one: ${JSON.stringify([applied(placed).repo, applied(bare).repo])}`);
    const misplaced = await run({ mode: 'issue', task: 'i', apply_prs: ['ROCm/aiter#777'] }, { ...triage([{ ...theirs, pr: '#777', repo: 'ROCm/aiter' }]),
      'implementer:implement': (ins) => (ins.work_package.kind === 'apply_pr' && ins.work_package.repo !== 'sgl-project/sglang'
        ? { wp: 'WP1', status: 'blocked', notes: `origin is sgl-project/sglang, and the package names ${ins.work_package.repo}#777: not fetched` }
        : DEFAULTS['implementer:implement'](ins)) });
    check(misplaced.result.status === 'blocked' && misplaced.result.stopped_at === 'Implement' && applied(misplaced).repo === 'rocm/aiter'
      && !misplaced.keys.includes('pr_engineer:comment') && !misplaced.keys.includes('test_engineer:unit') && !misplaced.result.existing_pr_result,
      `a pull request the triage places in another repository under this one's number is not fetched from origin: ${ended(misplaced)}`);
    // Setup says which repository the checkout's origin is, and the run places pull requests by it before any
    // package is made. One returned under this repository's number and placed in another is that repository's: it
    // is not applied, whatever word names it. One returned by its number alone is origin's, so a word that names
    // origin is a word for it, and nothing is asked; a word that names another repository is not.
    const origin = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), origin_repo: 'https://github.com/sgl-project/sglang.git' }) };
    const elsewhere777 = await run({ mode: 'issue', task: 'i', apply_prs: ['ROCm/aiter#777'] }, { ...origin, ...triage([{ ...theirs, pr: '#777', repo: 'ROCm/aiter' }]) });
    check(elsewhere777.result.status === 'ready_for_review' && applied(elsewhere777).kind !== 'apply_pr' && elsewhere777.keys.includes('investigator:diagnose')
      && notes(elsewhere777, 'Reproduce').some((t) => t.startsWith('rocm/aiter#777: named as a fix, but not as a pull request of this repository'))
      && notes(elsewhere777, 'Reproduce').some((t) => t.includes('ROCm/aiter#777: the triage did not find it as a pull request of this repository')),
      `a pull request placed in another repository than origin is not applied under origin's number: ${ended(elsewhere777)}, ${
        JSON.stringify(notes(elsewhere777, 'Reproduce'))}`);
    const byUrl = 'https://github.com/sgl-project/sglang/pull/40872';
    const known = await run({ mode: 'issue', task: 'i', apply_prs: [byUrl] }, { ...origin, ...triage(['#40872']) });
    check(known.result.status === 'ready_for_review' && applied(known).kind === 'apply_pr' && applied(known).repo === 'sgl-project/sglang',
      `with origin known, a word that names it is a word for the pull request the triage gave by its number: ${ended(known)}`);
    const notOrigin = await run({ mode: 'issue', task: 'i', apply_prs: ['https://github.com/ROCm/aiter/pull/40872'] }, { ...origin, ...triage(['#40872']) });
    check(notOrigin.result.status === 'ready_for_review' && applied(notOrigin).kind !== 'apply_pr'
      && notes(notOrigin, 'Reproduce').some((t) => t.includes('ROCm/aiter#40872: the triage did not find it as a pull request of this repository')),
      `and a word that names another repository is not: ${ended(notOrigin)}, ${JSON.stringify(notes(notOrigin, 'Reproduce'))}`);
    // The reproduction is told which pull requests the user's own word names: a reporter's commit that is a pull
    // request's head is its author's code, and that arm runs only for one of these. What the Intake read into a
    // request is not that word, and "none" names none.
    const word = (r) => (r.calls.find((c) => c.key === 'issue_triager:reproduce') || { ins: {} }).ins.approved_prs;
    const readOnly = await run({ mode: 'issue', task: 'i', request: 'the crash at TP8; someone opened 40872 for it', stop_after: 'Reproduce' },
      { 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read', task_def: { ...ins.given, mode: 'issue', task: 'i', apply_prs: ['#40872'] } }),
        ...triage([theirs]) });
    const refusedAll = await run({ mode: 'issue', task: 'i', apply_prs: 'none' }, triage([theirs]));
    const ranIt = (r) => r.keys.includes('issue_triager:reproduce');
    // A word that names a pull request and says "none" at once decides nothing, and is asked about. A run that
    // stops before its fix is not asked yet, and reproduces: the pull request it also names is not approved by it.
    for (const [how, args] of [['the field', { apply_prs: ['none', '#40872'] }], ['the answer', { answers: { apply_prs: ['none', '#40872'] } }]]) {
      for (const stop of ['Reproduce', 'Diagnose']) {
        const both = await run({ mode: 'issue', task: 'i', stop_after: stop, ...args }, triage([theirs]));
        check(both.result.status === 'stopped' && ranIt(both) && !(word(both) || []).length && !both.keys.includes('implementer:implement'),
          `"none" and a pull request at once, by ${how}, stopping after ${stop}: nothing is approved for the reproduction: ${ended(both)}, ${
            JSON.stringify(word(both))}`);
      }
    }
    check(eqList(word(placed), ['#40872']) && ranIt(readOnly) && !(word(readOnly) || []).length && ranIt(refusedAll) && !(word(refusedAll) || []).length,
      `the reproduction knows the user's word, and takes no reading or "none" for it: ${JSON.stringify([word(placed), word(readOnly), word(refusedAll)])}`);
    // The triager is given what the task names, to look it up, as Classify is.
    const named = await run({ mode: 'issue', task: 'i', apply_prs: ['https://github.com/sgl-project/sglang/pull/40872'] }, triage([theirs]));
    const tr = named.calls.find((c) => c.key === 'issue_triager:triage');
    check(eqList(tr.ins.named_prs, ['sgl-project/sglang#40872']) && applied(named).kind === 'apply_pr',
      `the triage is told which pull requests the task names: ${JSON.stringify(tr.ins.named_prs)}`);
    // A word that names its repository cannot be held against a pull request the triage gave by its number alone:
    // the number may be another repository's. It is neither taken for that pull request nor for one that was not
    // found, which would send the run to a fix of its own: the run asks, and the number is the answer.
    const url = 'https://github.com/sgl-project/sglang/pull/40872';
    const unplaced = await run({ mode: 'issue', task: 'i', apply_prs: [url] }, triage(['#40872']));
    const uq = ((unplaced.result.next || {}).ask || [])[0] || {};
    check(unplaced.result.status === 'needs_input' && unplaced.result.stopped_at === 'Triage' && !unplaced.keys.includes('implementer:implement')
      && /sgl-project\/sglang#40872 names a repository, and #40872 was found without one: say the number here/.test(uq.question || '')
      && !/does not say which/.test(uq.question || '') && eqList(uq.options || [], ['#40872', 'none']),
      `a word with a repository against a pull request given by number is asked about: ${ended(unplaced)}, ${uq.question}`);
    check(unplaced.result.next.rerun_with.apply_prs === '' && !notes(unplaced, 'Reproduce').length
      && !unplaced.result.phases.some((ph) => /did not find it/.test(ph.summary)),
      `it is not recorded as a pull request that was not found, and the rerun clears the field for the answer: ${JSON.stringify(unplaced.result.next.rerun_with)}`);
    const byNumber = await run({ mode: 'issue', task: 'i', answers: { apply_prs: '#40872' } }, triage(['#40872']));
    check(byNumber.result.status === 'ready_for_review' && applied(byNumber).kind === 'apply_pr',
      `answered by its number, the pull request is verified: ${ended(byNumber)}`);
    // "none": the run fixes the problem itself, with a diagnosis, and the pull request is not applied. A pull
    // request is still open for the problem: its priority stays the one it has with one.
    for (const args of [{ apply_prs: 'none' }, { answers: { apply_prs: 'none' } }]) {
      const no = await run({ mode: 'issue', task: 'i', ...args }, triage([theirs], { priority_without_pr: 'P0' }));
      check(no.result.status === 'ready_for_review' && no.keys.includes('investigator:diagnose') && applied(no).kind !== 'apply_pr'
        && !no.result.pr.comment_for && no.result.priority === 'P1'
        && notes(no, 'Reproduce').some((t) => t.startsWith('#40872 by mallory (contributor): open, and not applied') && t.endsWith('The run fixes the problem itself')),
        `with none the run diagnoses and fixes the problem itself: ${ended(no)}, ${JSON.stringify(notes(no, 'Reproduce'))}`);
      // The PR engineer writes a verification comment for the pull request it is given (existing_prs), and a pull
      // request of the run's own without one. The triage's action says neither: here it found a fix open, and the
      // branch holds the run's own.
      const own = no.calls.filter((c) => c.key === 'pr_engineer:pr').pop();
      check(own && !own.ins.existing_prs, `the PR engineer of a run that applied none is given no pull request to comment on: ${
        JSON.stringify(own && own.ins.existing_prs)}`);
    }
    // And one the user named where the triage chose to reproduce is the PR engineer's to comment on all the same.
    const chosen = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage([theirs], { action: 'reproduce' }));
    const told = chosen.calls.filter((c) => c.key === 'pr_engineer:pr').pop();
    check(chosen.result.status === 'ready_for_review' && applied(chosen).kind === 'apply_pr' && told && eqList(told.ins.existing_prs, ['#40872'])
      && eqList(chosen.result.pr.comment_for, ['#40872']),
      `a pull request verified after a triage of reproduce is the one the comment is for: ${ended(chosen)}, ${JSON.stringify(told && told.ins.existing_prs)}`);
    // A word that decides nothing is asked about again: taken for none, it would send the run to a fix of its own.
    const vague = await run({ mode: 'issue', task: 'i', answers: { apply_prs: 'not sure' } }, triage([theirs]));
    check(vague.result.status === 'needs_input' && vague.result.stopped_at === 'Triage', `a word that names none and does not say none is asked about: ${ended(vague)}`);
    // What the Intake read into a request is a reading, not the user's word: it is asked about, and offered first.
    const read = { 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read',
      task_def: { ...ins.given, mode: 'issue', task: 'i', apply_prs: ['#40901'] } }) };
    const reading = await run({ mode: 'issue', task: 'i', request: 'the crash at TP8; someone opened 40901 for it' }, { ...read, ...triage([theirs, other]) });
    const rq = ((reading.result.next || {}).ask || [])[0] || {};
    check(reading.result.status === 'needs_input' && reading.result.stopped_at === 'Triage' && eqList(rq.options || [], ['#40901', '#40872', 'none'])
      && /The request seems to name #40901: say so here to confirm it\./.test(rq.question || ''),
      `what the Intake read into the request is asked about, not applied: ${ended(reading)}, ${JSON.stringify(rq.options)}`);
    const confirmed = await run({ mode: 'issue', task: 'i', request: 'the crash at TP8; someone opened 40901 for it', answers: { apply_prs: '#40901' } },
      { ...read, ...triage([theirs, other]) });
    check(confirmed.result.status === 'ready_for_review' && applied(confirmed).goal.includes('#40901 at abc1234'),
      `confirmed in the answer, it is verified: ${ended(confirmed)}`);
    // A pull request the task names and the triage did not find open is not applied: the record says why, and
    // where no other is open the run fixes the problem itself.
    const closed = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage([{ ...theirs, state: 'closed' }]));
    check(closed.result.status === 'ready_for_review' && closed.keys.includes('investigator:diagnose') && applied(closed).kind !== 'apply_pr'
      && notes(closed, 'Reproduce').includes('named for verification, and not applied: #40872: it is closed'),
      `one that is closed is not applied: ${ended(closed)}, ${JSON.stringify(notes(closed, 'Reproduce'))}`);
    const missing = await run({ mode: 'issue', task: 'i', apply_prs: ['#999'] }, triage([theirs]));
    check(missing.result.status === 'ready_for_review' && applied(missing).kind !== 'apply_pr'
      && notes(missing, 'Reproduce').includes('named for verification, and not applied: #999: the triage did not find it as a pull request of this repository')
      && notes(missing, 'Reproduce').some((t) => t.startsWith('#40872 by mallory (contributor): open, and not applied: the task names the pull requests')),
      `one the triage did not find is not applied, and no other is taken in its place: ${ended(missing)}, ${JSON.stringify(notes(missing, 'Reproduce'))}`);
    // The word is for a pull request, whatever the triage decided: one it looked up and found open is verified
    // also where its own search found no fix (reproduce), and one it did not find is named in the record.
    const plain = (prs) => triage(prs, { action: 'reproduce' });
    const looked = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, plain([theirs]));
    check(looked.result.status === 'ready_for_review' && applied(looked).kind === 'apply_pr' && eqList(looked.result.pr.comment_for, ['#40872']),
      `a pull request the task names is verified where the triage finds it open: ${ended(looked)}`);
    const unfound = await run({ mode: 'issue', task: 'i', apply_prs: ['#999'] }, plain([]));
    check(unfound.result.status === 'ready_for_review' && applied(unfound).kind !== 'apply_pr'
      && notes(unfound, 'Reproduce').includes('named for verification, and not applied: #999: the triage did not find it as a pull request of this repository'),
      `one it did not find is named in the record, and the run fixes the problem itself: ${ended(unfound)}, ${JSON.stringify(notes(unfound, 'Reproduce'))}`);
    const unasked = await run({ mode: 'issue', task: 'i' }, plain([]));
    check(unasked.result.status === 'ready_for_review' && !notes(unasked, 'Reproduce').length && !unasked.calls.some((c) => c.ins.verify_only),
      `a triage that finds no fix, and a task that names none, is the run's own fix as before: ${ended(unasked)}`);
    // One of another repository is named, not applied.
    const foreign = await run({ mode: 'issue', task: 'i', apply_prs: 'none' }, triage([{ pr: 'ROCm/aiter#812', repo: 'ROCm/aiter', author: 'bob', state: 'open' }]));
    check(notes(foreign, 'Reproduce').some((t) => t.startsWith('ROCm/aiter#812: named as a fix, but not as a pull request of this repository')),
      `a pull request of another repository is not applied: ${JSON.stringify(notes(foreign, 'Reproduce'))}`);
    // The triage said push_existing_pr and gave no pull request: nothing is applied, and nothing is asked.
    const empty = await run({ mode: 'issue', task: 'i' }, triage([]));
    check(empty.result.status === 'ready_for_review' && empty.keys.includes('investigator:diagnose') && applied(empty).kind !== 'apply_pr'
      && notes(empty, 'Reproduce').some((t) => t.startsWith('the triage found an open fix (push_existing_pr) and returned no open pull request')),
      `a triage that names no pull request leaves the run to its own fix: ${ended(empty)}`);
    // The triage set the priority as for a problem with a fix open. Where none can be applied after all (it returned
    // none, or the one the task names is closed), the problem has the priority it has without one: a P0 gets the
    // workaround a P1 does not. Where an open one was declined (none, above), it is still open, and the priority stays.
    const priorities = async (prs, args) => {
      const r = await run({ mode: 'issue', task: 'i', ...args }, triage(prs, { priority_without_pr: 'P0' }));
      return `${r.result.priority}${r.result.phases.some((ph) => ph.phase === 'Triage' && ph.verdict === 'priority') ? ' (noted)' : ''}`;
    };
    const [unlisted, shut, declined, verified] = [await priorities([], {}), await priorities([{ ...theirs, state: 'closed' }], { apply_prs: ['#40872'] }),
      await priorities([theirs], { apply_prs: 'none' }), await priorities([theirs], { apply_prs: ['#40872'] })];
    // A component's own pull request is a fix under way that the run cannot apply: open, it keeps the priority.
    const aiter = { pr: 'ROCm/aiter#812', repo: 'ROCm/aiter', author: 'bob', association: 'MEMBER', head: '8120001', state: 'open' };
    const [elsewhere, goneElsewhere] = [await priorities([aiter], {}), await priorities([{ ...aiter, state: 'merged' }], {})];
    check(unlisted === 'P0 (noted)' && shut === 'P0 (noted)' && declined === 'P1' && verified === 'P1' && elsewhere === 'P1' && goneElsewhere === 'P0 (noted)',
      `the priority without a usable fix PR is taken where none is open after all, and not where one is: ${
        [unlisted, shut, declined, verified, elsewhere, goneElsewhere]}`);
    // The triage returns what the task names as well, looked up, whether or not it fixes the problem. One it does
    // not find to fix it (fixes: false) is open and no fix: it keeps no priority, in a component's repository or
    // in this one, where the user then declines it.
    const [lookedUp, declinedLookup] = [await priorities([{ ...aiter, fixes: false }], { apply_prs: ['ROCm/aiter#812'] }),
      await priorities([{ ...theirs, fixes: false }], { apply_prs: 'none' })];
    check(lookedUp === 'P0 (noted)' && declinedLookup === 'P0 (noted)',
      `a pull request that was only looked up for the task keeps no priority: ${[lookedUp, declinedLookup]}`);

    // A run that stops before its fix applies nothing, and is not asked.
    for (const stop of ['Triage', 'Reproduce', 'Diagnose']) {
      const early = await run({ mode: 'issue', task: 'i', stop_after: stop }, triage([theirs]));
      check(early.result.status === 'stopped' && !(early.result.next.ask || []).length && !early.keys.includes('implementer:implement'),
        `a run that stops after ${stop} is not asked for a word it does not need: ${ended(early)}`);
    }
    // The stop that made the question idle is lifted after the reproduction (the control file): the run asks then,
    // and still applies nothing without the word.
    let reproduced = false;
    const lifted = await run({ mode: 'issue', task: 'i', stop_after: 'Diagnose' }, { ...triage([theirs]),
      'issue_triager:reproduce': () => {
        reproduced = true;
        return DEFAULTS['issue_triager:reproduce']();
      } }, { control: () => (reproduced ? { stop_after: '' } : {}) });
    check(lifted.result.status === 'needs_input' && lifted.result.stopped_at === 'Reproduce' && !lifted.keys.includes('implementer:implement')
      && (((lifted.result.next || {}).ask || [])[0] || {}).field === 'apply_prs',
      `a stop the control file lifts after the reproduction leaves the question to be asked there: ${ended(lifted)}`);
    // Asked there, the reproduction has run the reporter's commit: the result says that no pull request was
    // applied, and does not say that nothing but main has run.
    check(/^The run stopped after Reproduce, before it applied any pull request: /.test(lifted.result.next.say)
      && !/any code that is not on main/.test(lifted.result.next.say),
      `asked after the reproduction, the result promises only what holds there: ${lifted.result.next.say}`);
    // A report with several problems: the run on another one asks for itself. The word was given for this run's problem.
    const several = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, triage([theirs], {
      other_problems: [{ problem: 'the TP2 startup failure', task: 'sgl-project/sglang#41299: the TP2 startup failure', priority: 'P1' }] }));
    const next = (several.result.next.start || [])[0] || { args: {} };
    check(several.result.status === 'ready_for_review' && next.args.mode === 'issue' && !('apply_prs' in next.args),
      `the run offered on another problem of the report does not carry the word: ${JSON.stringify(next.args)}`);
  }],
  ['issue: an existing fix PR is reproduced on main first and gated on that reproduction', async () => {
    const r = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872'], triage_path: `${RUN}/t.md` }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Triage', 'Reproduce', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Reply', 'Report']), `phases ${r.phases}`);
    const im = r.calls.find((c) => c.key === 'implementer:implement');
    check(im && im.ins.work_package.kind === 'apply_pr' && im.ins.work_package.goal.includes('#40872'), 'apply_pr work package');
    const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(v && v.ins.extra_gates[0].cmd === 'bash repro.sh', `issue_repro gate carries the reproduction: ${JSON.stringify(v && v.ins.extra_gates)}`);
    // The run ends in a comment for that pull request, as a ci run's does: the PR engineer is told which, and the
    // result says to post the comment, not to push a branch that has no pull request of its own.
    const pe = r.calls.find((c) => c.key === 'pr_engineer:pr');
    const n = r.result.next;
    check(pe && eqList(pe.ins.existing_prs, ['#40872']) && eqList(r.result.pr.comment_for, ['#40872']),
      `the PR engineer knows which pull request the comment is for: ${JSON.stringify(pe && pe.ins.existing_prs)}`);
    check(/^#40872 is verified: the comment for it is drafted at /.test(n.say) && /nothing is to be pushed/.test(n.say)
      && n.user.some((u) => u.startsWith('post the verification comment on #40872')) && !n.user.some((u) => /git push|^push /.test(u)),
      `the user is told to post the comment, not to push a branch: ${JSON.stringify(n)}`);
    // One pull request is verified in a run: several applied together would show nothing of each.
    const several = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872', ' #40901 '],
        triage_path: `${RUN}/t.md` }) });
    const first = several.calls.find((c) => c.key === 'implementer:implement').ins.work_package.goal;
    check(first.includes('#40872') && !first.includes('#40901') && eqList(several.result.pr.comment_for, ['#40872'])
      && several.result.phases.some((p) => p.phase === 'Reproduce' && p.summary === "#40872: open, and said to fix this problem; verified in "
        + "place of a fix of the run's own. Not verified in this run, which takes one: #40901"),
      `of several the first is verified and the others are named: ${first}`);
  }],
  ['issue: a root cause in an AMD component gets an issue drafted for that repository, and a workaround in the framework only for a P0', async () => {
    const draft = `${RUN}/component_issue.md`;
    const wps = [{ id: 'FIX1', goal: 'the reference path for the shapes that fail, HIP-only', kind: 'framework', files: ['python/sglang/a.py'], test: 't', depends_on: [] }];
    const advice = 'aiter 0.1.9 does not have it; --disable-aiter-moe avoids the path';
    const inAiter = (extra) => ({ verdict: 'fix_needed', root_cause: 'aiter: the fused MoE kernel reads past the last block',
      component: 'aiter', component_issue_path: draft, summary: advice, ...extra });
    const triage = (priority) => () => ({ priority, category: 'crash', action: 'reproduce', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` });
    const filed = (r) => (r.result.next.user || []).find((x) => x.includes('component_issue.md'));

    // Not a P0: no workaround, whatever the diagnosis planned. The run ends with the root cause, the reply and the draft.
    const p1 = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'), 'investigator:diagnose': () => inAiter({ work_packages: wps }) });
    check(p1.result.status === 'diagnosed' && p1.result.stopped_at === 'Diagnose', `a P1 ends at Diagnose: ${p1.result.status} at ${p1.result.stopped_at}`);
    check(!p1.keys.includes('implementer:implement'), 'nothing is implemented for it, although the diagnosis planned a workaround');
    check(p1.result.component_issue && p1.result.component_issue.component === 'aiter' && p1.result.component_issue.draft_path === draft,
      `the result names the component and the draft: ${JSON.stringify(p1.result.component_issue)}`);
    check(/in aiter's repository/.test(filed(p1) || ''), `the user is told to file the draft there: ${filed(p1)}`);
    const reply = p1.calls.find((c) => c.key === 'issue_triager:reply');
    check(reply && reply.ins.component_issue && reply.ins.component_issue.component === 'aiter', 'the reply is written knowing where the root cause is');
    // What the reporter can do meanwhile is said in the diagnosis' summary only: the reply and the report get it.
    const report = p1.calls.find((c) => c.key === 'director:report');
    check(reply.ins.component_issue.summary === advice && report.ins.component_issue.summary === advice && p1.result.component_issue.summary === advice
      && p1.result.phases.some((p) => p.phase === 'Diagnose' && p.verdict === 'component' && p.summary.includes(advice)),
      `the diagnosis' advice for the reporter reaches the reply, the report and the run record: ${JSON.stringify(p1.result.component_issue)}`);
    check(p1.result.phases.some((p) => p.phase === 'Diagnose' && p.verdict === 'component' && /only a P0/.test(p.summary)),
      `the run record says why no workaround was made: ${JSON.stringify(p1.result.phases.filter((p) => p.phase === 'Diagnose'))}`);

    // A P0 gets the workaround, as a fix like any other: reproduced, verified with the reproduction, measured.
    const p0 = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'), 'investigator:diagnose': () => inAiter({ work_packages: wps }) });
    check(p0.result.status === 'ready_for_review' && p0.keys.includes('implementer:implement') && p0.keys.includes('perf_engineer:perf_eval'),
      `a P0 gets the workaround, verified and measured: ${p0.result.status}`);
    check(/in aiter's repository/.test(filed(p0) || ''), 'and the draft for the component is still the user\'s to file: a workaround is not the fix');
    const impl = p0.calls.find((c) => c.key === 'implementer:implement');
    check(impl.ins.component_issue && impl.ins.component_issue.draft_path === draft, 'the implementer knows which issue the workaround is for');
    // A P0 no workaround serves ends as any diagnosis without a fix.
    const none = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'), 'investigator:diagnose': () => inAiter({ work_packages: [] }) });
    check(none.result.status === 'diagnosed' && !!filed(none) && none.result.component_issue.summary === advice,
      `a P0 with no workaround to make ends diagnosed, with the draft and why: ${none.result.status}`);
    // Only the four components are components: an empty one is a root cause in the framework, fixed at any priority.
    const empty = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => inAiter({ component: '', component_issue_path: '', work_packages: wps }) });
    check(empty.result.status === 'ready_for_review' && !empty.result.component_issue, `no component named: the framework's own fix goes on: ${empty.result.status}`);
    // A word that is no component ("none", a third-party library) is not an answer: it would stop the framework's own fix.
    for (const word of ['none', 'mooncake']) {
      const odd = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
        'investigator:diagnose': () => inAiter({ component: word, work_packages: wps }) });
      check(odd.result.status === 'blocked' && odd.result.stopped_at === 'Diagnose' && !odd.result.component_issue
        && odd.result.phases.some((p) => p.phase === 'Diagnose' && /no diagnosis/.test(p.summary)),
        `"${word}" is refused as an answer, not taken for a component: ${odd.result.status} at ${odd.result.stopped_at}`);
    }

    // A component named without a draft: the diagnosis is not done.
    const bare = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'),
      'investigator:diagnose': () => inAiter({ component_issue_path: '', work_packages: wps }) });
    check(bare.result.status === 'blocked' && bare.result.stopped_at === 'Diagnose' && !bare.keys.includes('implementer:implement'),
      `a component named without its draft stops at Diagnose: ${bare.result.status} at ${bare.result.stopped_at}`);

    // Only a diagnosis that establishes the root cause names a component: a suspicion is not an issue to file.
    for (const verdict of ['inconclusive', 'not_amd_side']) {
      const unsure = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
        'investigator:diagnose': () => inAiter({ verdict, work_packages: [] }) });
      check(unsure.result.status === 'diagnosed' && !unsure.result.component_issue && !filed(unsure),
        `${verdict}: no component is recorded, and no draft is given to file: ${unsure.result.status}, ${JSON.stringify(unsure.result.component_issue)}`);
      const reply = unsure.calls.find((c) => c.key === 'issue_triager:reply');
      check(reply && !reply.ins.component_issue, `${verdict}: nor does the reply name one`);
    }
    const onBase = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => inAiter({ verdict: 'baseline_bug', work_packages: [], known_issue: { id: 'KI-7', title: 'aiter reads past the block' } }) });
    check(onBase.result.status === 'diagnosed' && onBase.result.component_issue && !!filed(onBase),
      `the baseline's own bug, found in a component, has its draft: ${onBase.result.status}`);
    // A root cause in the framework is unchanged, at any priority.
    const own = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1') });
    check(own.result.status === 'ready_for_review' && !own.result.component_issue && !filed(own), 'a root cause in the framework is fixed as before');

  }],
  ['issue: a priority the experiments show otherwise than Triage graded it is the one the rest of the run goes by', async () => {
    // sglang #46831: P1 at Triage as needing a flag; Diagnose ran it at the default and it aborted the same way.
    const wps = [{ id: 'FIX1', goal: 'the reference path for the shapes that fail, HIP-only', kind: 'framework', files: ['python/sglang/a.py'], test: 't', depends_on: [] }];
    const why = 'P0, the default configuration (§2): E5 aborts the same way at the default --mem-fraction-static 0.91';
    const triage = (priority) => () => ({ priority, category: 'crash', action: 'reproduce', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` });
    const inAiter = (extra) => ({ verdict: 'fix_needed', root_cause: 'aiter: the fused MoE kernel reads past the last block', component: 'aiter',
      component_issue_path: `${RUN}/component_issue.md`, summary: '--disable-aiter-moe avoids the path', work_packages: wps, ...extra });
    const regrades = (r) => r.result.phases.filter((p) => p.phase === 'Diagnose' && p.verdict === 'priority');

    // Up to P0: a component's defect gets its workaround, which only a P0 gets.
    const cmd = 'bash e5_default.sh';
    const up = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => inAiter({ priority: 'P0', priority_reason: why, priority_cmd: cmd }) });
    check(up.result.status === 'ready_for_review' && up.result.priority === 'P0' && up.keys.includes('implementer:implement'),
      `a P1 the diagnosis shows at the default is a P0 and gets the workaround: ${up.result.status}, ${up.result.priority}`);
    check(regrades(up).length === 1 && regrades(up)[0].summary === `P1 before Diagnose, P0 after it: ${why}`,
      `the run record keeps both, with the reason: ${JSON.stringify(regrades(up))}`);
    check(eqList(up.result.priority_regrade, { from: 'P1', to: 'P0', reason: why, cmd }),
      `and the result keeps it whole, not cut down to a phase summary: ${JSON.stringify(up.result.priority_regrade)}`);
    // The configuration that made it a P0 is one the workaround has to serve: the fix is verified on it as well.
    const verifies = up.calls.filter((c) => c.key === 'verify_engineer:verify' || c.key === 'verify_engineer:recheck');
    check(verifies.length && verifies.every((c) => eqList(c.ins.extra_gates.map((g) => [g.gate, g.cmd]),
      [['issue_repro', 'bash repro.sh'], ['regrade_repro', cmd]])),
      `each verification has the regrade's experiment as a gate of the fix's own: ${JSON.stringify(verifies.map((c) => c.ins.extra_gates))}`);
    // A raise without the experiment to verify the fix on is not taken.
    const noCmd = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => inAiter({ priority: 'P0', priority_reason: why }) });
    check(noCmd.result.status === 'diagnosed' && noCmd.result.priority === 'P1' && !noCmd.result.priority_regrade
      && regrades(noCmd).length === 1 && /P0 returned without the command of the experiment that shows it: the run stays P1/.test(regrades(noCmd)[0].summary),
      `a P0 returned without its command leaves the issue P1: ${noCmd.result.status}, ${JSON.stringify(regrades(noCmd))}`);
    // The reproduction itself already is a gate.
    const onRepro = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => inAiter({ priority: 'P0', priority_reason: why, priority_cmd: 'bash repro.sh' }) });
    const rv = onRepro.calls.find((c) => c.key === 'verify_engineer:verify');
    check(onRepro.result.priority === 'P0' && rv && eqList(rv.ins.extra_gates.map((g) => g.gate), ['issue_repro']),
      `a regrade on the reproduction's own command adds no second gate: ${JSON.stringify(rv && rv.ins.extra_gates)}`);
    const impl = up.calls.find((c) => c.key === 'implementer:implement');
    check(up.calls.find((c) => c.key === 'investigator:diagnose').ins.priority === 'P1' && impl && impl.ins.priority === 'P0',
      'the diagnosis is asked with Triage\'s priority, and what comes after it gets the new one');
    const reply = up.calls.find((c) => c.key === 'issue_triager:reply');
    check(reply && reply.ins.phases.some((p) => p.phase === 'Diagnose' && p.verdict === 'priority')
      && eqList(reply.ins.priority_regrade, up.result.priority_regrade), 'the reply is written knowing the issue was regraded, and to what');
    // The workaround exists only because of the raise: the PR says so, and the reviewer checks the reason.
    for (const key of ['reviewer:review', 'pr_engineer:pr']) {
      const c = up.calls.find((x) => x.key === key);
      check(c && eqList(c.ins.priority_regrade, { from: 'P1', to: 'P0', reason: why, cmd }) && c.ins.component_issue,
        `${key} is told the workaround rests on Diagnose's P0, with its reason: ${JSON.stringify(c && c.ins.priority_regrade)}`);
    }

    // Down from P0: no workaround then, as for any P1.
    const narrower = 'P1, a specific configuration (§2): it fails only with --enable-dp-attention, which neither the defaults nor the recipe have';
    const down = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'),
      'investigator:diagnose': () => inAiter({ priority: 'P1', priority_reason: narrower }) });
    check(down.result.status === 'diagnosed' && down.result.priority === 'P1' && !down.keys.includes('implementer:implement')
      && down.result.phases.some((p) => p.phase === 'Diagnose' && p.verdict === 'component' && /the issue is P1/.test(p.summary)),
      `a P0 the diagnosis shows only under a narrower configuration gets no workaround: ${down.result.status}, ${down.result.priority}`);
    check(eqList(down.result.priority_regrade, { from: 'P0', to: 'P1', reason: narrower }),
      `a lower grade needs no command of its own: ${JSON.stringify(down.result.priority_regrade)}`);

    // A run that ends at Diagnose after a regrade names the root cause, not the regrade, as where it ended.
    const lower = 'P2, a developer tool (§2): only the benchmark script fails';
    const ends = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => ({ verdict: 'fix_needed', root_cause: 'bench_serving.py: --max-concurrency 0 divides by it',
        priority: 'P2', priority_reason: lower, work_packages: [], summary: 's' }) });
    check(ends.result.status === 'diagnosed' && ends.result.priority === 'P2' && /at Diagnose: bench_serving\.py: --max-concurrency 0 divides by it\./.test(ends.result.next.say),
      `the end names the root cause: ${ends.result.next.say}`);

    // A P0 the diagnosis lowered without what it rests on stays P0, and the run has no workaround to go on with.
    const unplanned = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'),
      'investigator:diagnose': () => inAiter({ priority: 'P1', priority_reason: '', work_packages: [] }) });
    check(unplanned.result.status === 'blocked' && unplanned.result.stopped_at === 'Diagnose' && unplanned.result.priority === 'P0'
      && !unplanned.keys.includes('implementer:implement')
      && unplanned.result.phases.some((p) => p.phase === 'Diagnose' && p.verdict === 'fail' && /planned for P1, which the run did not take/.test(p.summary)),
      `a P0 without the workaround it gets stops for a human: ${unplanned.result.status}, ${JSON.stringify(unplanned.result.phases.slice(-2))}`);
    const planned = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'),
      'investigator:diagnose': () => inAiter({ priority: 'P1', priority_reason: '' }) });
    check(planned.result.status === 'ready_for_review' && planned.result.priority === 'P0' && planned.keys.includes('implementer:implement'),
      `with a workaround planned all the same, the P0 goes on with it: ${planned.result.status}`);
    const baseBug = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P0'),
      'investigator:diagnose': () => inAiter({ verdict: 'baseline_bug', priority: 'P1', priority_reason: '', work_packages: [] }) });
    check(baseBug.result.status === 'diagnosed' && baseBug.result.priority === 'P0',
      `a baseline bug, which gets no fix of the run's own at any priority, ends diagnosed as before: ${baseBug.result.status}`);

    // A regrade without the rule and the experiment for it is not taken, and the record says so.
    const bare = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
      'investigator:diagnose': () => inAiter({ priority: 'P0', priority_reason: '  ' }) });
    check(bare.result.status === 'diagnosed' && bare.result.priority === 'P1' && !bare.keys.includes('implementer:implement')
      && regrades(bare).length === 1 && /without the rule and the experiment for it: the run stays P1/.test(regrades(bare)[0].summary)
      && !bare.calls.find((c) => c.key === 'issue_triager:reply').ins.priority_regrade,
      `a P0 returned without its reason leaves the issue P1: ${bare.result.status}, ${JSON.stringify(regrades(bare))}`);

    // The priority before Diagnose is not always Triage's: an open fix PR that failed can have changed it already.
    const pass = () => DEFAULTS['verify_engineer:verify']();
    const failing = () => ({ ...pass(), all_pass: false, left_running: '',
      failures: [{ gate: 'issue_repro', blocking: true, evidence: 'fails 3 of 3 with the PR applied' }] });
    const twice = await run({ mode: 'issue', task: 'i', apply_prs: ['#40872'] }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'crash', action: 'push_existing_pr', existing_prs: ['#40872'],
        priority_without_pr: 'P0', triage_path: `${RUN}/t.md`, reply_draft_path: `${RUN}/reply.md` }),
      'verify_engineer:verify': (ins, n) => (n === 1 ? failing() : pass()),
      'investigator:diagnose': () => inAiter({ priority: 'P1', priority_reason: narrower }) });
    check(twice.result.status === 'diagnosed' && twice.result.priority === 'P1'
      && regrades(twice).length === 1 && regrades(twice)[0].summary === `P0 before Diagnose, P1 after it: ${narrower}`,
      `the record names the priority Diagnose changed, not Triage's: ${twice.result.status}, ${JSON.stringify(regrades(twice))}`);

    // The same priority, or none: nothing to record.
    for (const priority of ['P1', '', undefined]) {
      const same = await run({ mode: 'issue', task: 'i' }, { 'issue_triager:triage': triage('P1'),
        'investigator:diagnose': () => inAiter(priority === undefined ? {} : { priority, priority_reason: why }) });
      check(same.result.status === 'diagnosed' && same.result.priority === 'P1' && !regrades(same).length,
        `${JSON.stringify(priority)}: the priority stays as triaged, with no entry for it: ${same.result.status}, ${JSON.stringify(regrades(same))}`);
    }
  }],
  ['issue: a reproduction without a command stops before any change', async () => {
    const r = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:reproduce': () => ({ reproduced: true, repro_cmd: '  ', evidence: 'segfault 3/3' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Reproduce', `status ${r.result.status}`);
    check(!r.keys.includes('investigator:diagnose'), 'no diagnosis without a reproduction command');
  }],
  ['issue: only a category from the list is accepted, and performance runs the evaluation', async () => {
    const odd = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P1', category: 'Performance', action: 'reproduce', triage_path: `${RUN}/t.md` }),
    });
    check(odd.result.status === 'blocked' && odd.result.stopped_at === 'Triage', `category Performance: ${odd.result.status}`);
    const perfTriage = { 'issue_triager:triage': () => ({ priority: 'P1', category: 'performance', action: 'reproduce', triage_path: `${RUN}/t.md` }) };
    const perf = await run({ mode: 'issue', task: 'i' }, {
      ...perfTriage,
      'issue_triager:reproduce': () => ({ reproduced: true, repro_cmd: 'bash bench.sh', perf_claim: 'decode tok/s back to 2400 at c32 (v0.5.21)', evidence: '1710 tok/s 3/3' }),
    });
    check(perf.phases.includes('Performance') && perf.result.status === 'ready_for_review', `performance issue: ${perf.phases}`);
    const pe = perf.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(pe && pe.ins.claim === 'decode tok/s back to 2400 at c32 (v0.5.21)', `the issue's number is the claim: ${pe && pe.ins.claim}`);
    const noNumber = await run({ mode: 'issue', task: 'i' }, perfTriage);
    check(noNumber.result.status === 'blocked' && noNumber.result.stopped_at === 'Reproduce', `no number to restore: ${noNumber.result.status}`);
  }],
  ['ci: infrastructure is handed over', async () => {
    const r = await run({ mode: 'ci', task: 'tracker #45847 cluster NIXL' }, {
      'ci_guardian:classify': () => ({ failure_class: 'infrastructure', failing_test_cmd: '', evidence: 'UCX interface errno 19', triage_path: `${RUN}/ci.md` }),
    });
    check(r.result.status === 'handed_off', `status ${r.result.status}`);
    check(!r.keys.includes('ci_guardian:bisect'), 'no bisect for infrastructure');
  }],
  ['ci: an open pull request that already fixes the failure is verified on the user\'s word, not fixed a second time', async () => {
    const classified = (out) => ({ 'ci_guardian:classify': () => ({ ...DEFAULTS['ci_guardian:classify'](), ...out }) });
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const mine = { pr: '#50220', repo: 'sgl-project/sglang', author: 'alice', association: 'MEMBER', head: 'abc1234', state: 'open' };
    const theirs = { pr: '#50231', repo: 'sgl-project/sglang', author: 'mallory', association: 'CONTRIBUTOR', head: 'def5678', state: 'open' };
    const applied = (r) => (r.calls.find((c) => c.key === 'implementer:implement') || { ins: {} }).ins.work_package || {};
    const r = await run({ mode: 'ci', task: 'c', apply_prs: ['#50220'] }, classified({ existing_prs: [mine] }));
    check(r.result.status === 'ready_for_review' && !r.keys.includes('ci_guardian:bisect'), `no culprit is searched for: ${ended(r)}`);
    check(eqList(r.phases, ['Setup', 'Classify', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    check(applied(r).kind === 'apply_pr' && applied(r).goal.startsWith('apply the existing fix #50220 at abc1234 ')
      && /failing test passes on every lane/.test(applied(r).test), `the pull request is applied at its head, not a fix planned: ${JSON.stringify(applied(r))}`);
    // The repository the classification places it in goes with the package: the implementer fetches by the number
    // from origin, and only where origin is that repository.
    check(applied(r).repo === 'sgl-project/sglang', `the package names the repository the pull request is in: ${JSON.stringify(applied(r).repo)}`);
    const ve = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(ve && ve.ins.extra_gates.length === 1 && ve.ins.extra_gates[0].gate === 'failing_test' && ve.ins.extra_gates[0].cmd === 'pytest test_x.py',
      `the failing test is the gate it must pass: ${JSON.stringify(ve && ve.ins.extra_gates)}`);
    const pe = r.calls.find((c) => c.key === 'pr_engineer:pr');
    check(pe && eqList(pe.ins.existing_prs, ['#50220']) && pe.ins.existing_pr.head === 'abc1234',
      `the PR engineer knows which pull request the comment is for, and at which commit: ${JSON.stringify(pe && pe.ins.existing_pr)}`);
    check(/^no gain is claimed: no slower than the baseline/.test(r.calls.find((c) => c.key === 'perf_engineer:perf_eval').ins.claim),
      'its speed is measured as a fix of the run\'s own is: no slower than the base');
    check(r.result.phases.some((p) => p.phase === 'Classify' && p.verdict === 'existing_fix' && p.summary.startsWith('#50220 by alice (member): open')),
      `the run record names it and its author: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Classify'))}`);
    // The run ends in a comment for that pull request: there is nothing of its own to push.
    const n = r.result.next;
    check(eqList(r.result.pr.comment_for, ['#50220']) && /^#50220 is verified: the comment for it is drafted at /.test(n.say)
      && /nothing is to be pushed/.test(n.say) && n.user.some((u) => u.startsWith('post the verification comment on #50220'))
      && !n.user.some((u) => /git push|^push /.test(u)), `the user is told to post the comment, not to push a branch: ${JSON.stringify(n)}`);

    // A pull request runs its author's code here, next to the keys the agents hold: the run applies one only on the
    // user's word, whoever wrote it. What the classification says of the author is a model's report of an
    // association, which does not show that the author can put code on main.
    for (const who of [mine, { ...mine, association: 'OWNER' }, { ...theirs, association: 'COLLABORATOR' }, theirs, { ...theirs, association: '' }]) {
      const asked = await run({ mode: 'ci', task: 'c' }, classified({ existing_prs: [who] }));
      const q = (asked.result.next.ask || [])[0] || {};
      check(asked.result.status === 'needs_input' && asked.result.stopped_at === 'Classify' && !asked.keys.includes('implementer:implement')
        && !asked.keys.includes('ci_guardian:bisect') && q.field === 'apply_prs' && eqList(q.options, [who.pr, 'none'])
        && /so the run applies one only on your word/.test(q.question),
        `a pull request by ${who.association || 'an author of unknown standing'} is not run without the user's word: ${ended(asked)}, ${JSON.stringify(q.options)}`);
      // The answer takes the place of a field the task left blank, which would otherwise win over it.
      check(asked.result.next.rerun_with.apply_prs === '' && asked.result.next.rerun_with.answers.apply_prs === null,
        `the rerun clears the field and waits for the answer: ${JSON.stringify(asked.result.next.rerun_with)}`);
    }
    const allowed = await run({ mode: 'ci', task: 'c', apply_prs: ['#50231'] }, classified({ existing_prs: [theirs] }));
    check(allowed.result.status === 'ready_for_review' && applied(allowed).goal.includes('#50231 at def5678') && !allowed.keys.includes('ci_guardian:bisect'),
      `named in the task, it is verified: ${ended(allowed)}`);
    const answered = await run({ mode: 'ci', task: 'c', answers: { apply_prs: '#50231' } }, classified({ existing_prs: [theirs] }));
    check(answered.result.status === 'ready_for_review' && applied(answered).goal.includes('#50231'), `the answer to the question does the same: ${ended(answered)}`);
    // The question asks for the number: a bare number, "PR 50231" and the pull request's URL all name it.
    for (const word of ['50231', ' #50231 ', 'PR 50231', 'pr #50231', 'https://github.com/sgl-project/sglang/pull/50231',
      'https://github.com/sgl-project/sglang/pull/50231/files', 'https://github.com/SGL-Project/SGLang/pull/50231', 'sgl-project/sglang#50231']) {
      const bare = await run({ mode: 'ci', task: 'c', answers: { apply_prs: word } }, classified({ existing_prs: [theirs] }));
      check(bare.result.status === 'ready_for_review' && applied(bare).goal.includes('#50231 at def5678') && !bare.keys.includes('ci_guardian:bisect'),
        `the answer ${JSON.stringify(word)} names the pull request: ${ended(bare)}, ${applied(bare).goal}`);
    }
    // A field the task set blank does not stand in the answer's way, in this run or in the one after the question.
    for (const blank of [[], '  ', ['']]) {
      const empty = await run({ mode: 'ci', task: 'c', apply_prs: blank }, classified({ existing_prs: [theirs] }));
      check(empty.result.status === 'needs_input' && empty.result.next.rerun_with.apply_prs === '',
        `a blank apply_prs (${JSON.stringify(blank)}) is no word: the run asks (${ended(empty)})`);
      const then = await run({ mode: 'ci', task: 'c', apply_prs: blank, ...empty.result.next.rerun_with, answers: { apply_prs: '#50231' } },
        classified({ existing_prs: [theirs] }));
      check(then.result.status === 'ready_for_review' && applied(then).goal.includes('#50231'), `and the answer is taken: ${ended(then)}`);
      const direct = await run({ mode: 'ci', task: 'c', apply_prs: blank, answers: { apply_prs: 'none' } }, classified({ existing_prs: [theirs] }));
      check(direct.result.status === 'ready_for_review' && direct.keys.includes('ci_guardian:bisect'),
        `"none" as the answer next to a blank field is taken too: ${ended(direct)}`);
    }
    const refused = await run({ mode: 'ci', task: 'c', apply_prs: 'none' }, classified({ existing_prs: [theirs] }));
    check(refused.result.status === 'ready_for_review' && refused.keys.includes('ci_guardian:bisect') && applied(refused).kind !== 'apply_pr'
      && !refused.result.pr.comment_for && refused.result.next.user.some((u) => /push/.test(u))
      && refused.result.phases.some((p) => p.phase === 'Classify' && /#50231 by mallory \(contributor\): open, and not applied/.test(p.summary)),
      `"none" has the run fix the failure itself, and nothing is asked again: ${ended(refused)}`);
    // The user's word alone decides which: a pull request the task does not name is not applied, whoever wrote it.
    const narrowed = await run({ mode: 'ci', task: 'c', apply_prs: ['#50231'] }, classified({ existing_prs: [mine, theirs] }));
    check(applied(narrowed).goal.includes('#50231') && !applied(narrowed).goal.includes('#50220'), `the task's word decides which: ${applied(narrowed).goal}`);

    // What the Intake read into a request is a model's reading, not the user's word: the run asks, and names it first.
    const read = { 'intake:define': (ins) => ({ status: 'ready', questions: [], summary: 'as read',
      task_def: { ...ins.given, mode: 'ci', task: 'c', apply_prs: ['#50231'] } }) };
    const inferred = await run({ mode: 'ci', task: 'c', request: 'the red job; someone opened 50231 for it' },
      { ...read, ...classified({ existing_prs: [mine, theirs] }) });
    const iq = (inferred.result.next.ask || [])[0] || {};
    check(inferred.result.status === 'needs_input' && inferred.result.stopped_at === 'Classify' && !inferred.keys.includes('implementer:implement')
      && eqList(iq.options, ['#50231', '#50220', 'none']) && /The request seems to name #50231: say so here to confirm it\./.test(iq.question),
      `a pull request the Intake read into the request is asked about, not applied: ${ended(inferred)}, ${JSON.stringify(iq.options)}`);
    const confirmed = await run({ mode: 'ci', task: 'c', request: 'the red job; someone opened 50231 for it', answers: { apply_prs: '#50231' } },
      { ...read, ...classified({ existing_prs: [mine, theirs] }) });
    check(confirmed.result.status === 'ready_for_review' && applied(confirmed).goal.includes('#50231 at def5678'),
      `confirmed in the answer, it is verified: ${ended(confirmed)}`);

    // What the user names is looked up: Classify is told, and only one it returns open, with the commit its branch
    // is at, is applied. A closed or a merged one is not reported as an open fix, and no revision is guessed.
    const told = (x) => (x.calls.find((c) => c.key === 'ci_guardian:classify') || { ins: {} }).ins.named_prs;
    check(eqList(told(allowed), ['#50231']) && eqList(told(r), ['#50220']) && told(refused) === undefined && eqList(told(inferred), ['#50231'])
      && eqList(told(await run({ mode: 'ci', task: 'c', answers: { apply_prs: 'https://github.com/sgl-project/sglang/pull/777' } }, classified({}))),
        ['sgl-project/sglang#777'])
      && told(await run({ mode: 'ci', task: 'c', answers: { apply_prs: 'not sure' } }, classified({}))) === undefined,
      `Classify is given the pull requests the task or the request names: ${JSON.stringify([told(allowed), told(r), told(refused), told(inferred)])}`);
    const pointed = await run({ mode: 'ci', task: 'c', apply_prs: ['#777'] },
      classified({ existing_prs: [{ pr: '#777', author: 'carol', association: 'NONE', head: '7770001', state: 'open' }] }));
    check(pointed.result.status === 'ready_for_review' && applied(pointed).goal.startsWith('apply the existing fix #777 at 7770001 ')
      && !pointed.keys.includes('ci_guardian:bisect'), `a pull request the task names is verified once Classify has looked it up: ${ended(pointed)}`);
    for (const [found, why] of [
      [[], '#777: the classification did not find it as a pull request of this repository'],
      [[{ pr: '#777', author: 'carol', head: '7770001', state: 'closed' }], '#777: it is closed'],
      [[{ pr: '#777', author: 'carol', head: '7770001', state: 'merged' }], '#777: it is merged'],
      [[{ pr: '#777', author: 'carol', head: '7770001' }], '#777: it is not said to be open'],
      [[{ pr: '#777', author: 'carol', state: 'open' }], '#777: the commit its branch is at is not known'],
      [[{ pr: 'ROCm/aiter#777', author: 'carol', head: '7770001', state: 'open' }], '#777: the classification did not find it as a pull request of this repository'],
    ]) {
      const gone = await run({ mode: 'ci', task: 'c', apply_prs: ['#777'] }, classified({ existing_prs: found }));
      check(gone.result.status === 'ready_for_review' && gone.keys.includes('ci_guardian:bisect') && applied(gone).kind !== 'apply_pr'
        && !gone.result.pr.comment_for
        && gone.result.phases.some((p) => p.phase === 'Classify' && p.summary === `named for verification, and not applied: ${why}`),
        `a named pull request that is not open with a known head (${why}) is not applied, and the run fixes the failure itself: ${ended(gone)}, ${
          JSON.stringify(gone.result.phases.filter((p) => p.phase === 'Classify').map((p) => p.summary))}`);
    }
    // A word that names its repository keeps it. Its number alone names another pull request in the framework's
    // repository, and a word given for aiter's #777 must not run sglang's #777 next to the keys: Classify is told
    // the repository, and only a pull request it places there is the one the word names.
    const unrelated = { pr: '#777', repo: 'sgl-project/sglang', author: 'dave', association: 'NONE', head: '7770002', state: 'open' };
    for (const word of ['https://github.com/ROCm/aiter/pull/777', 'ROCm/aiter#777', 'https://github.com/ROCm/aiter/pull/777/files']) {
      const other = await run({ mode: 'ci', task: 'c', answers: { apply_prs: word } }, classified({ existing_prs: [unrelated] }));
      check(other.result.status === 'ready_for_review' && other.keys.includes('ci_guardian:bisect') && applied(other).kind !== 'apply_pr'
        && !other.result.pr.comment_for && eqList(told(other), ['ROCm/aiter#777'])
        && other.result.phases.some((p) => p.phase === 'Classify'
          && p.summary === 'named for verification, and not applied: ROCm/aiter#777: the classification did not find it as a pull request of this repository'),
        `a word for another repository's pull request (${word}) does not run the framework's pull request of that number: ${ended(other)}, ${
          JSON.stringify(other.result.phases.filter((p) => p.phase === 'Classify').map((p) => p.summary))}`);
    }
    // The repository's name is compared without regard to case, as GitHub reads it, whichever side writes it how.
    const cased = await run({ mode: 'ci', task: 'c', apply_prs: ['https://github.com/sgl-project/sglang/pull/50231'] },
      classified({ existing_prs: [{ ...theirs, repo: 'SGL-Project/SGLang' }] }));
    check(cased.result.status === 'ready_for_review' && applied(cased).goal.includes('#50231 at def5678'),
      `a repository the classification writes in other letters is the same repository: ${ended(cased)}`);
    // Returned under its full name, as Classify is told to return it, it is one of another repository: not applied either.
    const elsewhere = await run({ mode: 'ci', task: 'c', apply_prs: ['ROCm/aiter#777'] },
      classified({ existing_prs: [{ pr: 'ROCm/aiter#777', repo: 'ROCm/aiter', author: 'carol', head: '7770001', state: 'open' }] }));
    check(elsewhere.result.status === 'ready_for_review' && elsewhere.keys.includes('ci_guardian:bisect') && applied(elsewhere).kind !== 'apply_pr',
      `nor is the other repository's own pull request applied to this tree: ${ended(elsewhere)}`);
    // Where the word names a repository and the classification does not say which one a pull request is in, the word
    // is held neither for that pull request nor against it. It is not applied, and it is not recorded as one that
    // was not found, which would send the run to a fix of its own: the run asks, and the number is the answer.
    const unplaced = await run({ mode: 'ci', task: 'c', apply_prs: ['https://github.com/sgl-project/sglang/pull/50231'] },
      classified({ existing_prs: [{ ...theirs, repo: undefined }] }));
    const uq = ((unplaced.result.next || {}).ask || [])[0] || {};
    check(unplaced.result.status === 'needs_input' && unplaced.result.stopped_at === 'Classify' && !unplaced.keys.includes('ci_guardian:bisect')
      && !unplaced.keys.includes('implementer:implement')
      && /sgl-project\/sglang#50231 names a repository, and #50231 was found without one: say the number here/.test(uq.question || '')
      && !unplaced.result.phases.some((ph) => /did not find it/.test(ph.summary)),
      `a pull request the classification does not place in the repository the word names is asked about, not applied: ${ended(unplaced)}, ${uq.question}`);

    // What the classification says of a pull request the task names goes to the user as it is: one it does not
    // find to fix the failure is not asked about as a fix.
    const lookedUp = await run({ mode: 'ci', task: 'c' }, classified({ existing_prs: [{ ...theirs, fixes: false }] }));
    const lq = ((lookedUp.result.next || {}).ask || [])[0] || {};
    check(lookedUp.result.status === 'needs_input' && / open, named by the task, and not found to fix this failure by the classification\. Verifying/.test(lq.question || '')
      && !/said to fix/.test(lq.question || ''),
      `a pull request the classification does not find to fix the failure is not asked about as a fix: ${lq.question}`);
    // With the repository of origin known from Setup, a pull request that came back without one is origin's: the
    // word that names origin is a word for it, and the run asks nothing. One placed elsewhere is not applied.
    const atOrigin = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), origin_repo: 'sgl-project/sglang' }) };
    const resolved = await run({ mode: 'ci', task: 'c', apply_prs: ['https://github.com/sgl-project/sglang/pull/50231'] },
      { ...atOrigin, ...classified({ existing_prs: [{ ...theirs, repo: undefined }] }) });
    check(resolved.result.status === 'ready_for_review' && applied(resolved).kind === 'apply_pr' && applied(resolved).repo === 'sgl-project/sglang',
      `with origin known, the pull request returned without a repository is the one the word names: ${ended(resolved)}`);
    const displaced = await run({ mode: 'ci', task: 'c', apply_prs: ['ROCm/aiter#50231'] },
      { ...atOrigin, ...classified({ existing_prs: [{ ...theirs, repo: 'ROCm/aiter' }] }) });
    check(displaced.result.status === 'ready_for_review' && displaced.keys.includes('ci_guardian:bisect') && applied(displaced).kind !== 'apply_pr',
      `one the classification places in another repository under this one's number is not applied: ${ended(displaced)}`);
    // An answer decides when it names a pull request or says none. Any other ("not sure", both at once) decides
    // nothing: taken for "none", it would send the run to a fix of its own without a word. The run asks again.
    for (const [word, said] of [['not sure', '"not sure"'], [['none', '#50231'], '"none, #50231"'], ['#50231 if it is safe', '"#50231 if it is safe"'],
      ['no', '"no"']]) {
      const vague = await run({ mode: 'ci', task: 'c', answers: { apply_prs: word } }, classified({ existing_prs: [theirs] }));
      const vq = (vague.result.next.ask || [])[0] || {};
      check(vague.result.status === 'needs_input' && vague.result.stopped_at === 'Classify' && !vague.keys.includes('ci_guardian:bisect')
        && !vague.keys.includes('implementer:implement') && vq.field === 'apply_prs' && eqList(vq.options, ['#50231', 'none'])
        && (vq.question || '').includes(`${said} does not say which: it names no pull request, or one and "none" at once.`)
        && vague.result.next.rerun_with.answers.apply_prs === null,
        `an answer that names no pull request and does not say none (${said}) is asked about again: ${ended(vague)}, ${vq.question}`);
    }
    for (const word of ['none', 'None', '"none"', ['none']]) {
      const no = await run({ mode: 'ci', task: 'c', answers: { apply_prs: word } }, classified({ existing_prs: [theirs] }));
      check(no.result.status === 'ready_for_review' && no.keys.includes('ci_guardian:bisect') && applied(no).kind !== 'apply_pr',
        `${JSON.stringify(word)} is the word for a fix of the run's own: ${ended(no)}`);
    }
    // With no open pull request to choose from, such an answer has nothing to decide: the run fixes the failure.
    const nothing = await run({ mode: 'ci', task: 'c', answers: { apply_prs: 'not sure' } }, classified({}));
    check(nothing.result.status === 'ready_for_review' && nothing.keys.includes('ci_guardian:bisect') && !(nothing.result.next.ask || []).length,
      `where no pull request is open, nothing is asked: ${ended(nothing)}`);

    // Nor is one the classification found itself asked about when it is not open with a head.
    const stale = await run({ mode: 'ci', task: 'c' }, classified({ existing_prs: [{ ...theirs, state: 'closed' }, { ...mine, head: '' }] }));
    check(stale.result.status === 'ready_for_review' && stale.keys.includes('ci_guardian:bisect') && !(stale.result.next.ask || []).length,
      `nothing is asked about a pull request that cannot be applied: ${ended(stale)}`);

    // One pull request is verified in a run: several applied together would show nothing of each.
    const two = await run({ mode: 'ci', task: 'c', apply_prs: ['#50220', '#50231'] }, classified({ existing_prs: [mine, theirs,
      { pr: 'ROCm/aiter#812', author: 'bob', association: 'MEMBER', state: 'open', head: '8120001' }] }));
    check(applied(two).goal.includes('#50220') && !applied(two).goal.includes('#50231') && eqList(two.result.pr.comment_for, ['#50220'])
      && two.result.phases.some((p) => p.phase === 'Classify' && /Not verified in this run, which takes one: #50231/.test(p.summary))
      && two.result.phases.some((p) => p.phase === 'Classify' && p.summary.startsWith('ROCm/aiter#812: named as a fix, but not as a pull request of this repository')),
      `the first is verified, the others are named: ${applied(two).goal}`);
    const foreign = await run({ mode: 'ci', task: 'c' }, classified({ existing_prs: [{ pr: 'ROCm/aiter#812', author: 'bob', association: 'MEMBER',
      state: 'open', head: '8120001' }] }));
    check(foreign.result.status === 'ready_for_review' && foreign.keys.includes('ci_guardian:bisect') && applied(foreign).kind !== 'apply_pr',
      `one of another repository cannot be applied to this tree: the culprit is found and fixed as before: ${ended(foreign)}`);
    // None named: as before.
    for (const none of [{}, { existing_prs: [] }]) {
      const plain = await run({ mode: 'ci', task: 'c' }, classified(none));
      check(plain.keys.includes('ci_guardian:bisect') && plain.result.status === 'ready_for_review' && !plain.result.pr.comment_for,
        `no open fix (${JSON.stringify(none)}): the bisect runs`);
    }
    // What is handed over is handed over, whatever fix is named for it.
    const flaky = await run({ mode: 'ci', task: 'c', apply_prs: ['#50220'] }, classified({ failure_class: 'flaky', existing_prs: [mine] }));
    check(flaky.result.status === 'handed_off' && !flaky.keys.includes('implementer:implement'), `a flaky failure is handed over all the same: ${ended(flaky)}`);
    // A failure on a number: the pull request must restore it.
    const perf = await run({ mode: 'ci', task: 'c', apply_prs: ['#50220'] }, classified({ existing_prs: [mine], performance: true,
      perf_claim: 'output throughput back above 1100 tok/s' }));
    check(perf.result.status === 'ready_for_review' && perf.calls.find((c) => c.key === 'perf_engineer:perf_eval').ins.claim === 'output throughput back above 1100 tok/s',
      `a performance failure is judged on its number with the existing fix too: ${ended(perf)}`);
    // An existing fix has no Bisect: a stop named for it holds before the fix is applied or asked about, and no fix starts without a model.
    for (const word of [['#50220'], undefined]) {
      const skipped = await run({ mode: 'ci', task: 'c', model_path: '', stop_after: 'Bisect', ...(word ? { apply_prs: word } : {}) },
        classified({ existing_prs: [mine] }));
      check(skipped.result.status === 'stopped' && skipped.result.stopped_at === 'Classify' && !skipped.keys.includes('implementer:implement')
        && !(skipped.result.next.ask || []).length,
        `stop_after=Bisect holds before the existing fix is ${word ? 'applied' : 'asked about'}: ${ended(skipped)}`);
    }
    let classifiedOnce = false;
    const lifted = await run({ mode: 'ci', task: 'c', model_path: '', stop_after: 'Bisect', apply_prs: ['#50220'] }, {
      'ci_guardian:classify': () => {
        classifiedOnce = true;
        return { ...DEFAULTS['ci_guardian:classify'](), existing_prs: [mine] };
      },
    }, { control: () => (classifiedOnce ? { stop_after: '' } : {}) });
    check(lifted.result.status === 'needs_input' && lifted.result.stopped_at === 'Classify' && !lifted.keys.includes('implementer:implement')
      && (((lifted.result.next || {}).ask || [])[0] || {}).field === 'model_path',
      `a stop the control file lifts starts no existing fix without a model: ${ended(lifted)}`);
    const later = await run({ mode: 'ci', task: 'c', stop_after: 'Verify', apply_prs: ['#50220'] }, classified({ existing_prs: [mine] }));
    check(later.result.status === 'stopped' && later.result.stopped_at === 'Verify' && later.keys.includes('implementer:implement'),
      `with a later stop the existing fix is applied and verified: ${ended(later)}`);
  }],
  ['ci: an existing fix PR that does not pass verification gets its comment, and the run then bisects and fixes the failure itself', async () => {
    // As for an issue: the pull request is verified as it is, and what it fails is its own. Nothing is repaired on
    // top of it. Its author gets a comment with what the run measured, the task branch goes back to the base, and
    // the run finds the culprit and writes a fix of its own, as for a failure nobody had opened a pull request for.
    const mine = { pr: '#50220', repo: 'sgl-project/sglang', author: 'alice', association: 'MEMBER', head: 'abc1234', state: 'open' };
    const existing = { 'ci_guardian:classify': () => ({ ...DEFAULTS['ci_guardian:classify'](), existing_prs: [mine] }) };
    const task = { mode: 'ci', task: 'c', apply_prs: ['#50220'] };
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const pass = () => DEFAULTS['verify_engineer:verify']();
    const failing = (gate, extra) => ({ ...pass(), all_pass: false, left_running: '',
      failures: [{ gate, blocking: true, evidence: 'fails 3 of 3 with the PR applied', ...extra }] });
    const packages = (r) => r.calls.filter((c) => c.key === 'implementer:implement').map((c) => c.ins.work_package.kind || 'framework');
    const comment = (r) => r.calls.find((c) => c.key === 'pr_engineer:comment');
    const fellBack = (r, at) => !!comment(r) && comment(r).ins.failed_at === at && comment(r).ins.existing_pr_result.prs === '#50220'
      && r.calls.some((c) => c.key === 'implementer:rollback' && c.ins.work_package.id === 'ALL')
      && r.keys.indexOf('ci_guardian:bisect') > r.keys.indexOf('pr_engineer:comment');

    // The failing test still fails with the pull request applied.
    const r = await run(task, { ...existing, 'verify_engineer:verify': (ins, n) => (n === 1 ? failing('failing_test') : pass()) });
    check(r.result.status === 'ready_for_review' && fellBack(r, 'Verify'),
      `the comment is drafted, the PR taken off the branch, and the run bisects: ${ended(r)}, calls ${r.keys.join(' ')}`);
    check(eqList(packages(r), ['apply_pr', 'framework']),
      `nothing is repaired on top of the pull request, and the run's own fix follows the bisect: ${packages(r)}`);
    check(eqList(r.phases, ['Setup', 'Classify', 'Implement', 'Verify', 'Investigate', 'Bisect', 'Implement', 'Verify', 'Performance', 'Review', 'PR',
      'Report']), `phases ${r.phases}`);
    const res = r.result.existing_pr_result;
    check(res && res.prs === '#50220' && res.failed_at === 'Verify' && /failing_test/.test(res.why) && res.comment_path === `${RUN}/pr_comment.md`,
      `the result says which pull request, where it failed and why, and where its comment is: ${JSON.stringify(res)}`);
    check(r.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'existing_fix_failed' && p.summary.startsWith('#50220 did not pass verification: ')),
      'and so does the run record');
    // After the fall-back the branch holds the run's own fix: no later role is told of a pull request under
    // verification, the PR phase writes a pull request of the run's own, and the result gives the push and the
    // link to add to the earlier comment.
    const after = r.calls.slice(r.keys.indexOf('pr_engineer:comment') + 1);
    check(after.length > 4 && after.every((c) => !(c.ins.existing_prs || []).length && !c.ins.existing_pr && !c.ins.verify_only),
      `after the comment no call is given the pull request: ${after.filter((c) => (c.ins.existing_prs || []).length || c.ins.existing_pr || c.ins.verify_only)
        .map((c) => c.key)}`);
    const toldOnly = r.calls.filter((c) => c.key === 'implementer:implement').map((c) => !!c.ins.verify_only);
    check(eqList(toldOnly, [true, false]), `only the pull request's package is applied verify-only: ${JSON.stringify(toldOnly)}`);
    const n = r.result.next;
    check(!r.result.pr.comment_for && n.user.some((u) => /push/.test(u))
      && n.user.some((u) => u.startsWith('post the comment on #50220') && u.endsWith("once the run's own pull request is open, add its link to that comment")),
      `the user has a comment to post there and the run's own pull request to push: ${JSON.stringify(n.user)}`);
    for (const key of ['ci_guardian:bisect', 'pr_engineer:pr', 'director:report']) {
      const c = r.calls.filter((x) => x.key === key).pop();
      check(c && c.ins.existing_pr_result && c.ins.existing_pr_result.prs === '#50220', `${key} knows that #50220 was verified first and did not pass`);
    }
    const own = r.calls.filter((c) => c.key === 'verify_engineer:verify')[1];
    check(own.ins.extra_gates[0].gate === 'failing_test' && own.ins.extra_gates[0].cmd === 'pytest test_x.py',
      `the run's own fix has the same failing test as its gate: ${JSON.stringify(own.ins.extra_gates)}`);

    // It no longer applies to main, or its own tests fail: each is the pull request's, at Implement.
    const blocked = await run(task, { ...existing,
      'implementer:implement': (ins) => (ins.work_package.kind === 'apply_pr'
        ? { wp: 'WP1', status: 'blocked', conflicts: ['python/sglang/a.py'], notes: 'main rewrote the function it patches' }
        : DEFAULTS['implementer:implement'](ins)) });
    check(blocked.result.status === 'ready_for_review' && fellBack(blocked, 'Implement')
      && /it no longer applies to the base: conflicts in python\/sglang\/a\.py/.test(comment(blocked).ins.failure),
      `a pull request that no longer applies: ${ended(blocked)}`);
    const red = await run(task, { ...existing,
      'test_engineer:unit': (ins) => (ins.work_package.kind === 'apply_pr'
        ? { wp: 'WP1', unit_pass: false, feature_off_unchanged: true, fails_without_change: null, left_running: '', incomplete: '', failed_in: 'pr',
          failure_summary: 'test_dcp_tp8 fails with the PR applied: AssertionError at step 3', evidence: `${RUN}/logs/unit_WP1.log` }
        : DEFAULTS['test_engineer:unit'](ins)) });
    const applyRounds = red.calls.filter((c) => c.key === 'implementer:implement' && c.ins.work_package.kind === 'apply_pr').length;
    check(red.result.status === 'ready_for_review' && fellBack(red, 'Implement') && applyRounds === 1,
      `one whose own tests fail is not repaired in a second round (${applyRounds} round): ${ended(red)}`);
    // Slower than the base on the task's client: measured, and its result to report.
    const slow = await run(task, { ...existing,
      'perf_engineer:perf_eval': (ins, k) => ({ ...DEFAULTS['perf_engineer:perf_eval'](), claim_reproduced: k > 1 }) });
    check(slow.result.status === 'ready_for_review' && fellBack(slow, 'Performance'), `one that is slower than the base: ${ended(slow)}`);

    // The run's own fix is a ci fix like any other: a culprit that is not confirmed stops it, with the comment
    // for the pull request drafted all the same.
    const lost = await run(task, { ...existing, 'verify_engineer:verify': () => failing('failing_test'),
      'ci_guardian:bisect': () => ({ culprit: 'abc', confirmed: false, work_packages: [] }) });
    check(lost.result.status === 'blocked' && lost.result.stopped_at === 'Bisect' && lost.result.existing_pr_result.comment_path === `${RUN}/pr_comment.md`
      && lost.result.next.user.some((u) => u.startsWith('post the comment on #50220') && !/add its link/.test(u)),
      `an unconfirmed culprit stops the run's own fix, and the comment stays to post: ${ended(lost)}, ${JSON.stringify(lost.result.next.user)}`);
    // A stop named for the phase the pull request failed in holds: the comment is drafted, the branch is back at
    // the base, and no bisect starts.
    const halted = await run({ ...task, stop_after: 'Verify' }, { ...existing, 'verify_engineer:verify': () => failing('failing_test') });
    check(halted.result.status === 'stopped' && halted.result.stopped_at === 'Verify' && !!comment(halted) && !halted.keys.includes('ci_guardian:bisect'),
      `a stop after the phase it failed in holds before the bisect: ${ended(halted)}`);
    // An accuracy problem: the pull request is held to the score coming back. A round that is accepted without
    // it (the gate left out, not run, or given as failed in words, with or without a score, where the round
    // lists no blocking failure for it) is an answer at odds with itself: the run reads no score out of the
    // words, nothing shows that the pull request failed, and the run stops for a human.
    const scored = { 'ci_guardian:classify': () => ({ ...DEFAULTS['ci_guardian:classify'](), existing_prs: [mine], accuracy: true,
      accuracy_claim: 'GSM8K back to 0.93 on GLM-5.3-Flash in test_gsm8k' }) };
    const claim = (said) => ({ ...scored, 'verify_engineer:verify': (ins, k) => (k === 1 ? { ...pass(), gates: { G2: 'pass', ...(said ? { accuracy_claim: said } : {}) } }
      : { ...pass(), gates: { G2: 'pass', accuracy_claim: 'pass 0.936, the claim is 0.93' } }) });
    for (const said of ['', 'not run: the test was skipped', 'fail: no score, the test stopped before it measured', 'fail 0/200 questions answered; no score',
      'fail 0.90, the claim is 0.93']) {
      const unshown = await run(task, claim(said));
      check(unshown.result.status === 'blocked' && unshown.result.stopped_at === 'Verify' && !comment(unshown)
        && !unshown.keys.includes('ci_guardian:bisect') && !unshown.keys.includes('implementer:rollback') && !unshown.result.existing_pr_result,
        `a round accepted with the claim ${said ? `"${said}"` : 'left out'} is no failure of the pull request: ${ended(unshown)}`);
    }
    // A score short of the claim is a blocking failure of its gate. That one is investigated, and placed: in the
    // pull request, which then gets its comment and the run its own fix, or in what the run added on top of it,
    // which is not the pull request's to answer for.
    const miss = (found) => ({ ...scored,
      'verify_engineer:verify': (ins, k) => (k === 1 ? { ...failing('accuracy_claim'), gates: { G2: 'pass', accuracy_claim: 'fail 0.90 (200 q), the claim is 0.93' } }
        : { ...pass(), gates: { G2: 'pass', accuracy_claim: 'pass 0.936, the claim is 0.93' } }),
      'investigator:investigate': () => ({ verdict: 'fix_needed', summary: 'the patch rounds the logits it rescales', work_packages: [WP('FIX1')], ...found }) });
    const short = await run(task, miss({}));
    check(short.result.status === 'ready_for_review' && fellBack(short, 'Verify') && short.keys.includes('investigator:investigate')
      && short.result.existing_pr_result.why.startsWith('accuracy_claim'),
      `a score reported short of the claim, as a blocking failure, is investigated and is the pull request's: ${ended(short)}, ${
        JSON.stringify(short.result.existing_pr_result)}`);
    const added = await run(task, miss({ in_additions: true }));
    check(added.result.status === 'ready_for_review' && !comment(added) && !added.keys.includes('ci_guardian:bisect') && !added.result.existing_pr_result
      && added.keys.includes('investigator:investigate'),
      `one the investigator places in what the run added is repaired there, and is not the pull request's: ${ended(added)}`);
    // One that passes is verified as before: a comment for it, no bisect, nothing of the run's own.
    const fine = await run(task, existing);
    check(fine.result.status === 'ready_for_review' && !comment(fine) && !fine.keys.includes('ci_guardian:bisect') && !fine.result.existing_pr_result
      && eqList(fine.result.pr.comment_for, ['#50220']), `a pull request that passes ends in its verification comment: ${ended(fine)}`);
  }],
  ['ci: code regression to a fix PR', async () => {
    const r = await run({ mode: 'ci', task: 'tracker cluster _check ImportError' });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Classify', 'Bisect', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(v && JSON.stringify(v.ins.extra_gates).includes('failing_test'), 'failing_test gate passed to verify');
  }],
  ['ci: a defect of an AMD component is drafted as an issue for that repository, and the lane is fixed as any other', async () => {
    const draft = `${RUN}/component_issue.md`;
    const filed = (r) => (r.result.next.user || []).find((x) => x.includes('component_issue.md'));
    const ciWps = [{ id: 'WP1', goal: 'pin aiter to the last version that passed', kind: 'framework', files: ['docker/rocm.Dockerfile'], test: 't', depends_on: [] }];
    const ci = await run({ mode: 'ci', task: 'c' }, {
      'ci_guardian:bisect': () => ({ culprit: 'abc (#1)', confirmed: true, work_packages: ciWps, component: 'aiter', component_issue_path: draft }) });
    check(ci.result.status === 'ready_for_review' && ci.keys.includes('implementer:implement'), `a CI failure is still fixed: ${ci.result.status}`);
    check(/in aiter's repository/.test(filed(ci) || '') && ci.result.component_issue.component === 'aiter', `and the component's defect is drafted: ${filed(ci)}`);
    const ciBare = await run({ mode: 'ci', task: 'c' }, {
      'ci_guardian:bisect': () => ({ culprit: 'abc (#1)', confirmed: true, work_packages: ciWps, component: 'aiter' }) });
    check(ciBare.result.status === 'blocked' && ciBare.result.stopped_at === 'Bisect', `without the draft the bisect is not done: ${ciBare.result.status}`);
    // A defect the lane cannot be fixed for here: the run stops, and the draft for the component is still the user's to file.
    const noFix = await run({ mode: 'ci', task: 'c' }, {
      'ci_guardian:bisect': () => ({ culprit: 'the image of 11-25 (aiter 0.1.12)', confirmed: true, work_packages: [], component: 'aiter',
        component_issue_path: draft, evidence: 'fails with aiter 0.1.12, passes with 0.1.11; no tag of 0.1.11 for rocm10' }) });
    check(noFix.result.status === 'blocked' && noFix.result.stopped_at === 'Bisect' && !noFix.keys.includes('implementer:implement')
      && noFix.result.component_issue && noFix.result.component_issue.draft_path === draft && /in aiter's repository/.test(filed(noFix) || '')
      && noFix.result.component_issue.summary.includes('passes with 0.1.11'),
      `with no fix planned, the draft and its evidence survive: ${noFix.result.status}, ${filed(noFix)}`);
    const unsure = await run({ mode: 'ci', task: 'c' }, {
      'ci_guardian:bisect': () => ({ culprit: 'abc (#1)', confirmed: false, work_packages: ciWps, component: 'aiter', component_issue_path: draft }) });
    check(unsure.result.status === 'blocked' && !unsure.result.component_issue, 'a culprit that is not confirmed names no component');
  }],
  ['ci: unconfirmed culprit blocks', async () => {
    const r = await run({ mode: 'ci', task: 'c' }, {
      'ci_guardian:bisect': () => ({ culprit: 'maybe', confirmed: false, work_packages: [WP('WP1')] }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Bisect', `status ${r.result.status}`);
  }],
  ['ci: a regression without a failing test command stops before the bisect', async () => {
    const r = await run({ mode: 'ci', task: 'c' }, {
      'ci_guardian:classify': () => ({ failure_class: 'code_regression', failing_test_cmd: '', evidence: 'red since 10-21', triage_path: `${RUN}/ci.md` }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Classify', `status ${r.result.status}`);
    check(!r.keys.includes('ci_guardian:bisect'), 'no bisect without the failing test');
  }],
  ['ci: main is judged first, on the lane\'s own image: a test that passes there has nothing to fix, and a lane this machine cannot be is handed over', async () => {
    const classified = (out, drop = []) => ({ 'ci_guardian:classify': () => {
      const a = { ...DEFAULTS['ci_guardian:classify'](), ...out };
      for (const k of drop) delete a[k];
      return a;
    } });
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const stale = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'passes',
      evidence: 'the job ran rocm720 of 11-17; the test passes on rocm720 of 11-25' }, ['failure_class']));
    check(stale.result.status === 'not_reproduced' && stale.result.stopped_at === 'Classify'
      && !stale.keys.includes('ci_guardian:bisect') && !stale.keys.includes('implementer:implement') && stale.keys.includes('director:report'),
      `a test that passes on main in the lane's newest image has nothing to fix: ${ended(stale)}`);
    check(stale.result.phases.some((p) => p.phase === 'Classify' && p.verdict === 'passes_on_main' && p.summary.includes('rocm720 of 11-25')),
      `the run record says which image it passes on: ${JSON.stringify(stale.result.phases.filter((p) => p.phase === 'Classify'))}`);
    check(!stale.keys.some((k) => k.startsWith('issue_triager:reply')) && !stale.result.reply_draft_path, 'and a ci run writes no reply');
    const merged = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'passes', fixed_by: '#50220',
      evidence: 'fails at the job\'s commit, passes on main' }));
    check(merged.result.status === 'fixed_on_main' && merged.result.fixed_by === '#50220'
      && merged.result.phases.some((p) => p.phase === 'Classify' && p.summary.startsWith('fixed by #50220: ')),
      `a fix that merged since is named: ${ended(merged)}, ${merged.result.fixed_by}`);
    const other = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'not_run',
      evidence: 'the lane is MI300X on rocm724; this machine is MI355X on rocm10' }));
    check(other.result.status === 'handed_off' && other.result.stopped_at === 'Classify' && !other.keys.includes('ci_guardian:bisect')
      && other.result.phases.some((p) => p.phase === 'Classify' && p.verdict === 'handed_off' && p.summary.includes(': the lane is MI300X')),
      `a lane this machine cannot be is handed over, with what it needs: ${ended(other)}`);
    for (const out of [{ on_main: 'fails' }, {}]) {
      const fails = await run({ mode: 'ci', task: 'c' }, classified(out));
      check(fails.result.status === 'ready_for_review' && fails.keys.includes('ci_guardian:bisect'),
        `a failure main shows there (${JSON.stringify(out)}) is classified and fixed as before: ${ended(fails)}`);
    }
    const noClass = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'fails' }, ['failure_class']));
    check(noClass.result.status === 'blocked' && noClass.result.stopped_at === 'Classify' && /has no class/.test(JSON.stringify(noClass.result.phases)),
      `a failure of main without a class stops before the bisect: ${ended(noClass)}`);
    // What only a fix needs is not asked of a failure that needs none: the answer may leave it out altogether.
    const bare = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'passes', performance: true }, ['failure_class', 'failing_test_cmd']));
    check(bare.result.status === 'not_reproduced' && !bare.calls.some((c) => c.key === 'ci_guardian:classify' && c.n > 1),
      `neither a class, a command to verify a fix with, nor a number to restore, and the answer is taken as it is: ${ended(bare)}`);
    const away = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'not_run', evidence: 'the lane is rocm724' }, ['failure_class', 'failing_test_cmd']));
    check(away.result.status === 'handed_off', `nor of a lane this machine cannot be: ${ended(away)}`);
    // A cluster is several tests on one lane or more: what passed says nothing of what was not run.
    const part = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'passes', unchecked: 'the two tests on rocm724',
      evidence: 'all five pass on rocm720 of 11-25' }, ['failure_class']));
    check(part.result.status === 'handed_off' && part.result.stopped_at === 'Classify' && !part.keys.includes('ci_guardian:bisect')
      && part.result.phases.some((p) => p.phase === 'Classify' && p.verdict === 'handed_off'
        && p.summary.includes('part of the task was not run: the two tests on rocm724') && p.summary.includes('all five pass')),
      `a task of which a part was not run is handed over, not called resolved: ${ended(part)}`);
    // A failure of the CI's own, or an intermittent one, is handed over whatever a rerun of the test shows here.
    for (const cls of ['infrastructure', 'flaky']) {
      for (const verdict of ['passes', 'not_run', 'fails']) {
        const own = await run({ mode: 'ci', task: 'c' }, classified({ on_main: verdict, failure_class: cls, failing_test_cmd: '',
          evidence: 'the runner lost communication at 02:14' }));
        check(own.result.status === 'handed_off' && own.result.stopped_at === 'Classify' && !own.keys.includes('ci_guardian:bisect')
          && own.result.phases.some((p) => p.phase === 'Classify' && p.verdict === cls && p.summary.includes('the runner lost communication')),
          `${cls} with main "${verdict}" is handed over with its class and evidence, not ended as nothing to fix: ${ended(own)}`);
      }
    }
    // Three passes here do not undo an intermittence the lane itself has shown on that commit and image: Classify
    // answers "fails" with the class flaky, its command and the lane's runs, and the run hands that over. It is
    // neither ended as nothing to fix nor bisected and fixed.
    const lane = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'fails', failure_class: 'flaky',
      evidence: 'passes 3 of 3 here; the lane ran commit 4f1c2aa on rocm720 of 11-25 five times: 2 failed, 3 passed' }));
    check(lane.result.status === 'handed_off' && lane.result.stopped_at === 'Classify' && !lane.keys.includes('ci_guardian:bisect')
      && !lane.keys.includes('implementer:implement')
      && lane.result.phases.some((p) => p.phase === 'Classify' && p.verdict === 'flaky' && p.summary.includes('2 failed, 3 passed')),
      `a test that passes here and is intermittent in the lane's own runs is handed over as flaky: ${ended(lane)}`);
    // The part not run is kept whole in the result however the run ends: a note keeps 600 characters of it.
    const long = `the tests on rocm724: ${'test_x, '.repeat(120)}and more`;
    for (const out of [{ on_main: 'passes' }, { on_main: 'not_run' }, { on_main: 'fails' }]) {
      const kept = await run({ mode: 'ci', task: 'c' }, classified({ ...out, unchecked: long }));
      const report = kept.calls.find((c) => c.key === 'director:report');
      check(kept.result.unchecked === long && report && report.ins.unchecked === long,
        `main "${out.on_main}": the part not run reaches the result and the report whole (${kept.result.unchecked.length} characters): ${ended(kept)}`);
    }
    // Where part fails and part was not run, what fails is fixed, and the run says what the fix does not answer for.
    const mixed = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'fails', unchecked: 'the two tests on rocm724' }));
    check(mixed.result.status === 'ready_for_review' && mixed.keys.includes('ci_guardian:bisect') && mixed.result.unchecked === 'the two tests on rocm724'
      && mixed.result.phases.some((p) => p.phase === 'Classify' && p.verdict === 'unchecked' && p.summary.includes('the two tests on rocm724')),
      `a failure of main with a part not run is fixed, and the part is kept in the run record and the result: ${ended(mixed)}`);
    const report = mixed.calls.find((c) => c.key === 'director:report');
    check(report && report.ins.unchecked === 'the two tests on rocm724', 'the report is written knowing it');
    // The failure came in after the task's base: a fix on that base would fix nothing.
    const later = await run({ mode: 'ci', task: 'c' }, classified({ on_main: 'not_run',
      evidence: 'fails on main at abc1234, passes on the task worktree at 0ld5ha: start the task on main' }, ['failure_class', 'failing_test_cmd']));
    check(later.result.status === 'handed_off' && !later.keys.includes('ci_guardian:bisect')
      && later.result.phases.some((p) => p.phase === 'Classify' && p.summary.includes('passes on the task worktree at 0ld5ha')),
      `a failure main shows and the task's own tree does not is not fixed on that tree: ${ended(later)}`);
    // Every test three times can outlast the call: it is told its limit, and what it did not reach is unchecked.
    const told = stale.calls.find((c) => c.key === 'ci_guardian:classify');
    check(told.ins.time_limit_min > 0 && !Number.isNaN(Date.parse(told.ins.deadline_utc)),
      `the classification is told its limit and when it ends: ${told.ins.time_limit_min} min, ${told.ins.deadline_utc}`);
    // A task that only asks whether main still fails stops at Classify, and needs neither a model nor a client.
    const ask = await run({ mode: 'ci', task: 'c', model_path: '', client_script: '', stop_after: 'Classify' },
      classified({ on_main: 'passes', evidence: 'passes on rocm720 of 11-25' }, ['failure_class', 'failing_test_cmd']));
    check(ask.result.status === 'not_reproduced' && !(ask.result.questions || []).length,
      `stop_after=Classify gets the verdict without a model or a client: ${ended(ask)}`);
  }],
  ['perf: a hand-off owner outside the list is rejected', async () => {
    const r = await run({ mode: 'perf', task: 'p' }, {
      'architect:perf_plan': () => ({ work_packages: [WP('WP1')], handoffs: [{ id: 'O2', owner: 'kernel-workflow' }], gate_ok: true }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Plan', `status ${r.result.status}`);
  }],
  ['perf: no measured win drops the change', async () => {
    const r = await run({ mode: 'perf', task: 'DeepSeek-V4.1 decode on MI355X' }, {
      'perf_engineer:perf_eval': () => ({ claim_reproduced: false, held_out_ok: true, guards_ok: true, workload_unchanged: true, path_ok: true, summary: '-0.3% within noise' }),
    });
    check(r.result.status === 'dropped' && r.result.stopped_at === 'Performance', `status ${r.result.status}`);
    check(r.keys.includes('implementer:rollback'), 'change rolled back');
    check(r.result.handoffs.some((h) => h.owner === 'kernel_workflow'), 'kernel opportunity handed off');
  }],
  ['perf: a measurement not run because another job held a GPU drops nothing and judges nothing', async () => {
    const r = await run({ mode: 'perf', task: 'DeepSeek-V4.1 decode on MI355X' }, {
      'perf_engineer:perf_eval': () => ({ claim_reproduced: false, held_out_ok: true, guards_ok: true, workload_unchanged: true, path_ok: true,
        not_run: 'GPU 5: pid 91234 holds 61440 MiB', summary: 'not run' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Performance', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(!r.keys.includes('implementer:rollback'), 'nothing is rolled back on a measurement that did not run');
    check(r.result.phases.some((p) => p.phase === 'Performance' && p.summary === 'not run: GPU 5: pid 91234 holds 61440 MiB'),
      'the note says who held which GPU');
  }],
  ['perf: a profile not run because another job used a GPU stops at Profile and names the job, not the serving path', async () => {
    const r = await run({ mode: 'perf', task: 'p' }, {
      'perf_engineer:profile': () => ({ analysis_path: '', path_ok: false, opportunities: [], not_run: 'GPU 3: VRAM 88%, GPU 100%, pid 4242' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Profile', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(r.result.phases.some((p) => p.phase === 'Profile' && p.summary === 'not run: GPU 3: VRAM 88%, GPU 100%, pid 4242'),
      `the note: ${JSON.stringify(r.result.phases.filter((p) => p.phase === 'Profile'))}`);
  }],
  ['feature: another job on a pinned GPU warns the user before the Verify round starts, and the round goes on', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:gpus': () => ({ in_use: 'GPU 1: VRAM 12%, GPU 40%, pid 777' }),
    });
    check(r.result.status === 'ready_for_review' && !r.keys.includes('investigator:investigate'), `status ${r.result.status}`);
    check(r.result.phases.some((p) => p.phase === 'Verify' && p.verdict === 'warning' && p.summary.includes('GPU 1: VRAM 12%')),
      'the warning is in the run record, for the report');
    const warned = r.lines.findIndex((l) => l.includes('warning: another job uses a pinned GPU before Verify round 0'));
    const started = r.lines.findIndex((l) => l.includes('verify_engineer#0'));
    check(warned >= 0 && started > warned, `in the log before the round starts: warning at ${warned}, round at ${started}`);
    check(eqList(r.keys.filter((k) => k.startsWith('verify_engineer:')), ['verify_engineer:gpus', 'verify_engineer:verify']),
      `one check per round: ${r.keys.filter((k) => k.startsWith('verify_engineer:'))}`);
  }],
  ['feature: a GPU check that cannot run stops Setup as blocked with its reason, not as a busy machine', async () => {
    const why = "ROCR_VISIBLE_DEVICES is set ('1'): it renumbers the GPUs every server sees; unset it where InferPilot runs";
    const r = await run({ mode: 'feature', task: 't' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: '', baseline_status: 'fail', baseline: why, gpu_ids: '' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Setup', `status ${r.result.status} at ${r.result.stopped_at}`);
    check(r.result.phases.some((p) => p.phase === 'Setup' && p.summary === why), 'the reason is kept');
    check((r.result.next || {}).say.includes('Fix what it names') && !(r.result.next || {}).rerun_with, `next: ${JSON.stringify(r.result.next)}`);
  }],
  ['perf: with held_out on, a gain that vanishes at the held-out operating point is dropped', async () => {
    const r = await run({ mode: 'perf', task: 'p', held_out: true }, {
      'perf_engineer:perf_eval': () => ({ claim_reproduced: true, held_out_ok: false, guards_ok: true, workload_unchanged: true, path_ok: true,
        summary: '+9% at c64, -0.2% at the held-out c32 / seed 2' }),
    });
    check(r.result.status === 'dropped' && r.result.stopped_at === 'Performance', `status ${r.result.status}`);
    check(r.keys.includes('implementer:rollback'), 'the fitted change is rolled back');
    check(r.result.phases.some((p) => p.phase === 'Performance' && p.summary.includes('held-out')), 'the report says why');
    const feature = await run({ mode: 'feature', task: 't', held_out: true }, {
      'perf_engineer:perf_eval': () => ({ claim_reproduced: true, held_out_ok: false, guards_ok: true, workload_unchanged: true, path_ok: true }),
    });
    check(feature.result.status === 'blocked' && feature.result.stopped_at === 'Performance', `feature: ${feature.result.status}`);
    const noClaim = await run({ mode: 'feature', task: 't' }, {
      'director:spec': () => ({ spec_path: `${RUN}/feature_spec.md`, gates_measurable: true, perf_claim: '' }),
      'perf_engineer:perf_eval': () => ({ claim_reproduced: true, held_out_ok: false, guards_ok: true, workload_unchanged: true, path_ok: true }),
    });
    check(noClaim.result.status === 'ready_for_review' && noClaim.keys.includes('perf_engineer:perf_eval'),
      `no claimed gain, held_out off: no slowdown reproduced is enough: ${noClaim.result.status}`);
  }],
  ['perf: held_out, guards, sweep and tune are off by default, and every role sees them', async () => {
    const vanish = {
      'perf_engineer:perf_eval': () => ({ claim_reproduced: true, held_out_ok: false, guards_ok: true, workload_unchanged: true, path_ok: true }),
    };
    const perf = await run({ mode: 'perf', task: 'p' }, vanish);
    check(perf.result.status === 'ready_for_review', `perf, held_out off: ${perf.result.status}`);
    const feature = await run({ mode: 'feature', task: 't' }, vanish);
    check(feature.result.status === 'ready_for_review', `feature, held_out off: ${feature.result.status}`);
    const pe = feature.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(pe && pe.ins.held_out === false && pe.ins.guards === false && pe.ins.sweep === false && pe.ins.tune === false,
      `off for the perf engineer: ${JSON.stringify(pe && [pe.ins.held_out, pe.ins.guards, pe.ins.sweep, pe.ins.tune])}`);
    const asked = await run({ mode: 'feature', task: 't', held_out: 'true', guards: true, sweep: true, tune: 'true' });
    const sp = asked.calls.find((c) => c.key === 'director:spec');
    check(sp && sp.ins.held_out === true && sp.ins.guards === true && sp.ins.sweep === true, 'on for the spec when the task sets them');
    const ar = asked.calls.find((c) => c.key === 'architect:design');
    check(ar && ar.ins.tune === true, 'tune reaches the architect, which adds a tuning package only then');
  }],
  ['feature: stress, the one field of the workload stress test, is off by default, and every role sees it', async () => {
    const plain = await run({ mode: 'feature', task: 't' });
    const off = ['director:spec', 'verify_engineer:verify', 'investigator:investigate', 'reviewer:review']
      .map((k) => plain.calls.find((c) => c.key === k)).filter(Boolean);
    check(off.length >= 3 && off.every((c) => c.ins.stress === false),
      `off for every role: ${JSON.stringify(off.map((c) => [c.key, c.ins.stress]))}`);
    check(!('stress' in plain.result.task_def), 'and not in the definition the run records');
    // Long context and stability are one test now, the client kept up on long prompts: no role is given a field
    // of either gate, or a long-context test to run beside the load.
    const gone = (c) => Object.keys(c.ins).filter((k) => /^(long_context|stability|long_context_script)$/.test(k));
    check(off.every((c) => !gone(c).length), `no role reads a field of the gates before G3: ${JSON.stringify(off.map(gone))}`);
    const asked = await run({ mode: 'feature', task: 't', stress: 'true', client_script: '/s/client.sh' });
    const sp = asked.calls.find((c) => c.key === 'director:spec');
    const ve = asked.calls.find((c) => c.key === 'verify_engineer:verify');
    check(asked.result.status === 'ready_for_review' && sp && sp.ins.stress === true, 'on for the spec when the task sets it');
    check(ve && ve.ins.stress === true, 'on for the verify engineer, which runs G3 only then');
    check(ve && ve.ins.client_script === '/s/client.sh' && ve.ins.server_script, `which is given the client G3 keeps up, and the server: ${ve && ve.ins.client_script}`);
    check(asked.result.task_def.stress === true, `the definition the run records has the field, as the word it is: ${JSON.stringify(asked.result.task_def)}`);
    check([sp, ve].every((c) => c && !gone(c).length), `with the gate on, no role is given a long-context test either: ${JSON.stringify([sp, ve].map((c) => c && gone(c)))}`);
  }],
  ['perf: measured win to a PR', async () => {
    const r = await run({ mode: 'perf', task: 'p', apply_prs: ['#46329'] });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Profile', 'Plan', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    const p = r.calls.find((c) => c.key === 'architect:perf_plan');
    check(p && eqList(p.ins.apply_prs, ['#46329']), 'apply_prs reach the planner');
  }],
  ['perf: a Verify that ended without a result is run again from Verify on the task as the run validated it, its candidate pull requests among it', async () => {
    const ended = (r) => `${r.result.status} at ${r.result.stopped_at}`;
    const given = (r, key) => (r.calls.find((c) => c.key === key) || { ins: {} }).ins;
    const asRunner = (args, rr) => ({ ...args, ...rr, ...(rr.answers ? { answers: { ...(args.answers || {}), ...rr.answers } } : {}) });
    // The candidate pull requests of a perf task are the task itself. Where the Intake read them in the request,
    // they go on with the rest of the definition, as fields, and the request is not read for them again.
    const words = { request: 'make decode faster on /models/m, 8192 tokens in, 1024 out, 64 at a time; #46329 and #46400 may help' };
    const read = { mode: 'perf', task: 'p', model_path: '/models/m', workload: { isl: 8192, osl: 1024, conc: 64 }, server_script: '/s/server.sh',
      client_script: '/s/client.sh', apply_prs: ['#46329', '#46400'] };
    const reading = (def) => ({ 'intake:define': (ins) => ({ status: 'ready', task_def: { ...def, ...ins.given }, questions: [] }) });
    const first = await run(words, { ...reading(read), 'verify_engineer:verify': () => null });
    const rr = first.result.next.rerun_with || {};
    check(ended(first) === 'blocked at Verify' && given(first, 'director:report').run_state.verify_unfinished === true
      && first.result.next.say.startsWith('Verify ended without a result: the verify engineer returned nothing')
      && rr.resume_from === 'verify' && rr.run_dir === RUN && rr.stop_after === '' && rr.request === '' && rr.mode === 'perf' && rr.task === 'p'
      && eqList(rr.apply_prs, read.apply_prs) && eqList(rr.workload, read.workload),
      `a perf run whose Verify ended without a result offers to run it again, on the definition the run validated: ${ended(first)}, ${JSON.stringify(rr)}`);
    // Read a second time, the request could come to one pull request of the two: the run started from the rerun
    // calls no Intake, and is held to run.json with both.
    const recorded = { 'director:resume': (ins) => ({ ...DEFAULTS['director:resume'](ins), task_definition: first.result.task_def }) };
    const otherwise = reading({ ...read, apply_prs: ['#46329'] });
    const second = await run(asRunner(words, rr), { ...otherwise, ...recorded });
    check(!second.keys.includes('intake:define') && !second.keys.includes('architect:perf_plan') && ended(second) === 'ready_for_review at PR'
      && eqList(given(second, 'director:setup').apply_prs, read.apply_prs),
      `the run started from it has the pull requests the run had, and reads no request for them: ${ended(second)}, ${
        JSON.stringify(given(second, 'director:setup').apply_prs)}`);
    const fewer = await run({ ...asRunner(words, rr), apply_prs: ['#46329'] }, recorded);
    check(fewer.result.status === 'blocked' && fewer.result.stopped_at === 'Setup' && !fewer.keys.includes('verify_engineer:verify')
      && fewer.result.phases.some((p) => p.phase === 'Setup' && p.summary.includes('(apply_prs not as its run.json has them)')),
      `a resume given other pull requests than the run had would verify another change, and measures nothing: ${ended(fewer)}`);
    // Nor are they lost where that run stops after Verify, and the task is run again from its start.
    const stopped = { ...asRunner(words, rr), stop_after: 'Verify' };
    const halted = await run(stopped, { ...otherwise, ...recorded });
    const hr = halted.result.next.rerun_with || {};
    check(ended(halted) === 'stopped at Verify' && hr.stop_after === '' && hr.resume_from === '' && hr.run_dir === '' && hr.request === ''
      && eqList(hr.apply_prs, read.apply_prs), `a resumed perf run that stops after Verify offers the task from its start: ${ended(halted)}, ${JSON.stringify(hr)}`);
    const over = await run(asRunner(stopped, hr), otherwise);
    check(!over.keys.includes('intake:define') && !over.keys.includes('director:resume') && over.phases[1] === 'Profile'
      && eqList(given(over, 'architect:perf_plan').apply_prs, read.apply_prs),
      `and the plan of the run that starts over has its candidates: ${ended(over)}, ${JSON.stringify(given(over, 'architect:perf_plan').apply_prs)}`);
  }],
  ['perf: only kernel-level opportunities are handed off', async () => {
    const r = await run({ mode: 'perf', task: 'p' }, {
      'architect:perf_plan': () => ({ work_packages: [], handoffs: [{ id: 'O2', owner: 'kernel_workflow' }], gate_ok: true }),
    });
    check(r.result.status === 'handed_off' && r.result.stopped_at === 'Plan', `status ${r.result.status}`);
  }],
  ['scan: collect and dispatch without code changes', async () => {
    const r = await run({ mode: 'scan', framework_dir: '' });
    check(r.result.status === 'queued', `status ${r.result.status}`);
    check(eqList(r.phases, ['Collect', 'Dispatch', 'Report']), `phases ${r.phases}`);
    check(!r.keys.some((k) => k.startsWith('implementer')), 'no implementer in scan');
    check(r.result.queue && r.result.queue[0].priority === 'P0', 'queue surfaced');
    const collect = r.calls.find((c) => c.key === 'scout:collect').ins;
    check(eqList(collect.sources, ['ci', 'issues', 'upstream']) && collect.rescan === false,
      `the daily report's sources by default, no rescan: ${collect.sources} ${collect.rescan}`);
    check(r.result.daily_report_url === '' && (r.result.next.user || []).some((u) => u.includes(`${RUN}/daily_report.md`)),
      `a daily report the director did not share is the user's to share: ${JSON.stringify(r.result.next.user)}`);
    const director = r.calls.find((c) => c.key === 'director:report');
    check(director.ins.share_daily_report === true, 'a queued scan has the director share its daily report');
    const contract = JSON.parse(/## Output contract[\s\S]*?```json\n([\s\S]*?)\n```/.exec(director.prompt)[1]).required;
    check(['daily_report_url', 'daily_report_action'].every((f) => contract.includes(f)),
      `a scan's report must say how its daily report went out, empty when it did not: ${contract}`);
    const url = 'https://github.com/At1a8/inferpilot/issues/7';
    const report = (action) => () => ({ report_path: `${RUN}/run_report.md`, summary: 'done', daily_report_url: url, daily_report_action: action });
    const shared = await run({ mode: 'scan', framework_dir: '' }, { 'director:report': report('created') });
    check(shared.result.daily_report_url === url && shared.result.next.say.includes(url)
      && !(shared.result.next.user || []).some((u) => u.includes('daily_report.md')),
      `one the director shared is named, and not asked of the user: ${JSON.stringify(shared.result.next)}`);
    const before = await run({ mode: 'scan', framework_dir: '' }, { 'director:report': report('exists') });
    check(before.result.next.say.includes('before this scan') && before.result.next.say.includes(`${RUN}/daily_report.md`)
      && !(before.result.next.user || []).some((u) => u.includes('daily_report.md')),
      `that day's report, shared before this scan, is named as such, and this scan's stays a file: ${before.result.next.say}`);
    // A scan names what it found, not what the user allows: the pull request an issue or a ci run may apply is not
    // offered with the task, so that the run started from it asks. A perf task's candidates are the task itself.
    const offers = await run({ mode: 'scan', framework_dir: '' }, { 'dispatcher:dispatch': () => ({ queue_path: `${RUN}/task_queue.md`, matrix_changes: 0, top: [
      { rank: 1, task: 'rocm720 unit lane red', type: 'ci', priority: 'P0', source: 'ci',
        task_def: { mode: 'ci', task: 'https://github.com/sgl-project/sglang/actions/runs/1', framework_dir: '/sgl-workspace/sglang', apply_prs: ['#50231'],
          // what is no field of a task definition: an answer or a request here would stand for the user's word in the run it starts
          answers: { apply_prs: '#50231' }, request: 'the red lane; verify 50231 for it', approved_by: 'the scan' } },
      { rank: 2, task: 'A/B two decode PRs', type: 'perf', priority: 'P2', source: 'upstream',
        task_def: { mode: 'perf', task: 'decode throughput', framework_dir: '/sgl-workspace/sglang', apply_prs: ['#46329'] } },
      { rank: 3, task: 'a crash at TP8 with an open fix', type: 'issue', priority: 'P1', source: 'issues',
        task_def: { mode: 'issue', task: 'sgl-project/sglang#41299', framework_dir: '/sgl-workspace/sglang', apply_prs: ['#40872'] } }] }) });
    const [ciOffer, perfOffer, issueOffer] = offers.result.next.start || [];
    check(ciOffer && ciOffer.args.mode === 'ci' && !('apply_prs' in ciOffer.args) && ciOffer.args.framework_dir === '/sgl-workspace/sglang'
      && perfOffer && eqList(perfOffer.args.apply_prs, ['#46329']),
      `a ci task a scan offers names no pull request to apply: ${JSON.stringify(offers.result.next.start)}`);
    check(issueOffer && issueOffer.args.mode === 'issue' && !('apply_prs' in issueOffer.args) && issueOffer.args.task === 'sgl-project/sglang#41299',
      `nor does an issue it offers: ${JSON.stringify(issueOffer)}`);
    check(eqList(Object.keys(ciOffer.args).sort(), ['framework_dir', 'inferpilot_dir', 'mode', 'task']),
      `and carries the fields of a task definition and nothing else, no answer and no request, so that the run it starts asks (the ci scenario): ${
        JSON.stringify(Object.keys(ciOffer.args))}`);
    // Nor does a scan say what a model is in the user's place (text_model): the run it starts hears Setup, and the user.
    const worded = await run({ mode: 'scan', framework_dir: '' }, { 'dispatcher:dispatch': () => ({ queue_path: `${RUN}/task_queue.md`, matrix_changes: 0, top: [
      { rank: 1, task: 'a diffusion model returns black images', type: 'issue', priority: 'P1', source: 'issues',
        task_def: { mode: 'issue', task: 'sgl-project/sglang#41300', framework_dir: '/sgl-workspace/sglang', model_path: '/models/sd', text_model: true } }] }) });
    const wordOffer = (worded.result.next.start || [])[0];
    check(wordOffer && wordOffer.args.model_path === '/models/sd' && !('text_model' in wordOffer.args),
      `an issue task a scan offers says nothing of what its model is: ${JSON.stringify(wordOffer && wordOffer.args)}`);
    // Nor does a scan turn G3 on (stress): what a model put in a definition would reach the run it starts as the
    // caller's own field, which nothing asks about, and start a load of more than two days on nobody's word.
    for (const mode of ['issue', 'ci', 'feature', 'perf']) {
      for (const stress of [true, 'true', false]) {
        const loaded = await run({ mode: 'scan', framework_dir: '' }, { 'dispatcher:dispatch': () => ({ queue_path: `${RUN}/task_queue.md`, matrix_changes: 0, top: [
          { rank: 1, task: 'a crash under load', type: 'issue', priority: 'P1', source: 'issues',
            task_def: { mode, task: 'sgl-project/sglang#41301', framework_dir: '/sgl-workspace/sglang', goal: 'no crash', stress } }] }) });
        const offer = (loaded.result.next.start || [])[0];
        check(offer && offer.args.mode === mode && offer.args.goal === 'no crash' && !('stress' in offer.args),
          `a ${mode} task a scan offers does not turn G3 on (stress ${JSON.stringify(stress)}): ${JSON.stringify(offer && offer.args)}`);
      }
    }
    const scanDoc = readFileSync(path.join(INFERPILOT, 'roles', 'dispatcher.md'), 'utf8').replace(/\s+/g, ' ');
    check(scanDoc.includes("Never set `stress`: G3's load of more than two days starts on the user's word"), 'the dispatcher is told not to set stress');
    const failed = await run({ mode: 'scan', framework_dir: '' }, { 'dispatcher:dispatch': () => null });
    check(failed.result.status === 'blocked' && failed.result.stopped_at === 'Dispatch'
      && failed.calls.find((c) => c.key === 'director:report').ins.share_daily_report === false,
      `a scan whose Dispatch failed shares nothing: ${failed.result.status} at ${failed.result.stopped_at}`);
    const late = await run({ mode: 'scan', framework_dir: '', agent_timeout_ms: 100 }, {
      'director:report': async () => {
        await new Promise((resolve) => setTimeout(resolve, 400));
        return report('created')();
      },
    });
    check((late.result.next.user || []).some((u) => u.includes('may still share') && u.includes(`${RUN}/daily_report.md`)),
      `a director that timed out may still share the report: the user waits for it first: ${JSON.stringify(late.result.next.user)}`);
    // Whoever shares it by hand must be able to write to the repository: anyone can open an issue there, and the
    // next scan takes one for a report, and for the dashboard it goes on from, only when its account can write.
    for (const scan of [late, r]) {
      const told = (scan.result.next.user || []).filter((u) => u.includes(`${RUN}/daily_report.md`));
      check(told.length === 1 && told[0].includes('with an account that can write to InferPilot\'s repository (an issue of any other account is no '
        + 'report to the next scan), once python3 '),
      `the user is told whose issue is a report: ${JSON.stringify(told)}`);
      // Nothing says that a report the director did not share may go out: one whose dashboard is missing must not
      // go around the check by being shared by hand.
      check(told.length === 1 && told[0].includes(`once python3 ${INFERPILOT}/scripts/daily_report.py check ${RUN}/daily_report.md passes (no report `
        + 'goes out without its model support dashboard; exit 7 says how it gets one), as a new issue there, unless that day\'s is there already; '
        + `python3 ${INFERPILOT}/scripts/share_daily_report.py ${RUN}/daily_report.md does all of it`),
      `the user is told to check the report before sharing it by hand: ${JSON.stringify(told)}`);
    }
  }],
  ['scan: the effort and long mark the dispatcher gives each task reach the tasks to start', async () => {
    const def = (n) => ({ mode: 'issue', task: `https://github.com/sgl-project/sglang/issues/${n}` });
    const r = await run({ mode: 'scan', framework_dir: '' }, {
      'dispatcher:dispatch': () => ({ queue_path: `${RUN}/task_queue.md`, matrix_changes: 0, top: [
        { rank: 1, task: 'a crash', priority: 'P1', source: 'issues', effort: { agent_h: 1, gpu_h: 1 }, long: false, task_def: def(1) },
        { rank: 2, task: 'a soak-only divergence', priority: 'P1', source: 'issues', effort: { agent_h: 10, gpu_h: 16 }, long: true, task_def: def(2) },
        { rank: 3, task: 'a TP8 accuracy loss', priority: 'P1', source: 'issues', effort: { agent_h: 6, gpu_h: 8 }, long: false, task_def: def(3) },
        { rank: 4, task: 'a doc fix', priority: 'P2', source: 'issues', task_def: def(4) },
      ] }),
    });
    check(r.result.queue[1].long === true && r.result.queue[1].effort.gpu_h === 16, 'the queue keeps effort and long');
    check(r.result.queue[2].long === true, 'a task estimated at 6 GPU hours or more is long even where the dispatcher marked it not');
    const [a, b, c, d] = r.result.next.start;
    check(a.long === false && b.long === true && b.effort.gpu_h === 16 && c.long === true,
      `the tasks to start carry it: ${JSON.stringify(r.result.next.start)}`);
    check(d.long === null && !('effort' in d), `a task without an estimate is not offered as short: ${JSON.stringify(d)}`);
    check(/4 tasks are ranked .*; each starts as a run of its own\. 2 of them are long \(6 GPU hours or more: #2, #3\): start each apart from the queue/
      .test(r.result.next.say), `the long tasks are named: ${r.result.next.say}`);
    check(/#4 has no effort estimate: how long it takes is unknown/.test(r.result.next.say), `next.say: ${r.result.next.say}`);
    const rep = r.calls.find((x) => x.key === 'director:report');
    check(rep && JSON.stringify((rep.ins.long_corrected || []).map((t) => t.rank)) === '[3]',
      `the report is told which marks InferPilot corrected, to fix the files before sharing: ${JSON.stringify(rep && rep.ins.long_corrected)}`);
    const plain = await run({ mode: 'scan', framework_dir: '' });
    check(!/is long|are long/.test(plain.result.next.say) && plain.result.next.start.every((s) => s.long === null)
      && /has no effort estimate/.test(plain.result.next.say), `a queue without estimates says so, not that its tasks are short: ${plain.result.next.say}`);
    check((plain.calls.find((x) => x.key === 'director:report').ins.long_corrected || []).length === 0, 'nothing to correct, nothing told');
  }],
  ['scan: the model support dashboard goes with every scan: the roles are told where it is, and the user how far it moved', async () => {
    const at = `${RUN}/model_support.json`;
    const dispatch = (changes) => ({ 'dispatcher:dispatch': () => ({ queue_path: `${RUN}/task_queue.md`,
      top: [{ rank: 1, task: 'a crash', priority: 'P1', source: 'issues', task_def: { mode: 'issue', task: 'https://github.com/sgl-project/sglang/issues/1' } }],
      ...(changes === undefined ? {} : { matrix_changes: changes }) }) });
    const r = await run({ mode: 'scan', framework_dir: '' });
    // The scout makes it in the run directory it creates; whoever comes after is told where it is.
    check(!('model_support_path' in r.calls.find((c) => c.key === 'scout:collect').ins), 'the scout is given no path: no run directory exists yet');
    for (const key of ['dispatcher:dispatch', 'director:report']) {
      const c = r.calls.find((x) => x.key === key);
      check(c && c.ins.model_support_path === at, `${key} is told where the scan's dashboard is: ${c && c.ins.model_support_path}`);
    }
    for (const [role, command] of [['scout', 'model_support.py refresh'], ['dispatcher', 'model_support.py render'],
      ['director', 'model_support.py render'],
      // the reports a dashboard goes on from where the previous one has none: those shared, saved as files
      ['scout', 'daily_report.py shared --out-dir "$(mktemp -d)"'], ['scout', 'move the shared reports you saved into it as `RUN_DIR/shared/`'],
      ['dispatcher', 'which the scout saved when it started (`RUN_DIR/shared/*.md`)'],
      // what the scan could not read of the shared reports, or did not count, is said: in the scout's notes, and in the report's
      ['scout', 'Say there as well what it writes on stderr when it does answer'],
      ['dispatcher', 'What it says of the shared reports (they could not be read, or one was left out'],
      ['dispatcher', 'goes into the report\'s Notes'],
      ['scout', 'whose account can write there'], ['director', 'whose account cannot write to the repository']]) {
      const doc = readFileSync(path.join(INFERPILOT, 'roles', `${role}.md`), 'utf8').replace(/\s+/g, ' ');
      check(doc.includes(command), `roles/${role}.md does not give the command for its part: ${command}`);
    }
    // The daily report is where the dashboard is kept: no scan writes the repository's table, so the curator, the
    // one role that changes knowledge/, has no part in it and proposes no pull request for it.
    check(!readFileSync(path.join(INFERPILOT, 'roles', 'curator.md'), 'utf8').includes('model_support'),
      'roles/curator.md has a part in the dashboard: a scan would write the repository\'s table, and propose it');
    const phaseOf = (run_) => run_.result.phases.find((p) => p.phase === 'Dispatch') || {};
    check(String(phaseOf(r).summary).endsWith('model support dashboard: 2 cell(s) changed'), `the run's record: ${phaseOf(r).summary}`);
    // Since what, section 5 says: a scan whose previous report had no dashboard counts against the repository's table.
    check(r.result.matrix_changes === 2
      && r.result.next.say.includes(' The model support dashboard changed in 2 cells (section 5 of the daily report).')
      && !r.result.next.say.includes('since the previous report'),
    `the user is told that the dashboard moved: ${r.result.next.say}`);
    const one = await run({ mode: 'scan', framework_dir: '' }, dispatch(1));
    check(one.result.next.say.includes('changed in 1 cell (section 5'), `one cell is one cell: ${one.result.next.say}`);
    for (const changes of [0, undefined]) {
      const none = await run({ mode: 'scan', framework_dir: '' }, dispatch(changes));
      check(none.result.status === 'queued' && none.result.matrix_changes === 0 && !none.result.next.say.includes('model support dashboard')
        && String(phaseOf(none).summary).endsWith('model support dashboard: 0 cell(s) changed'),
      `a dashboard that did not move (${changes}) is not news: ${none.result.next.say} | ${phaseOf(none).summary}`);
    }
    // A checkout whose table is older than the one the last report was written with makes no dashboard (refresh
    // stops): the queue stands, and the report, which has none, is shared by nobody, the user included.
    const outdated = await run({ mode: 'scan', framework_dir: '' }, { 'dispatcher:dispatch': () => ({ queue_path: `${RUN}/task_queue.md`,
      top: [{ rank: 1, task: 'a crash', priority: 'P1', source: 'issues', task_def: { mode: 'issue', task: 'https://github.com/sgl-project/sglang/issues/1' } }],
      matrix_changes: 0, dashboard_outdated: true }) });
    const told = outdated.calls.find((c) => c.key === 'director:report').ins;
    check(outdated.result.status === 'queued' && told.share_daily_report === false && told.dashboard_outdated === true,
      `the director of a scan without a dashboard shares nothing: ${JSON.stringify([told.share_daily_report, told.dashboard_outdated])}`);
    check(String(phaseOf(outdated).summary).includes('not made, this checkout\'s table is older than the last report\'s')
      && outdated.result.next.say.includes('has no model support dashboard and was not shared'),
      `the run says why: ${phaseOf(outdated).summary} | ${outdated.result.next.say}`);
    const left = outdated.result.next.user || [];
    check(left.some((u) => u.includes(`git -C ${INFERPILOT} pull`) && u.includes('is not to be shared'))
      && !left.some((u) => /share .*daily_report\.md with an account/.test(u)),
      `the user is told to update the checkout, not to share the report by hand: ${JSON.stringify(left)}`);
    check(r.calls.find((c) => c.key === 'director:report').ins.dashboard_outdated === false
      && r.calls.find((c) => c.key === 'director:report').ins.share_daily_report === true, 'and any other scan shares its report');
    // It is the scout that reads the report first. What it says of its collection reaches the dispatcher, which
    // makes the dashboard where the scout left none; and where the scout's own stopped for a checkout that is too
    // old, no dashboard is shared, whatever the dispatcher returns.
    const scoutOf = (more) => ({ 'scout:collect': () => ({ lock: 'acquired', run_dir: RUN, candidates_path: `${RUN}/candidates.json`,
      counts: { ci: 1 }, ...more }) });
    const noted = await run({ mode: 'scan', framework_dir: '' }, scoutOf({ notes: ' refresh failed: main could not be checked out ' }));
    const given = noted.calls.find((c) => c.key === 'dispatcher:dispatch').ins;
    check(given.scout_notes === 'refresh failed: main could not be checked out' && given.dashboard_outdated === false,
      `the dispatcher is told what the scout said: ${JSON.stringify([given.scout_notes, given.dashboard_outdated])}`);
    const silent = (await run({ mode: 'scan', framework_dir: '' }, scoutOf({}))).calls.find((c) => c.key === 'dispatcher:dispatch').ins;
    check(!silent.scout_notes && silent.dashboard_outdated === false,
      `a scout that said nothing: no notes, and the dashboard is to be made: ${JSON.stringify([silent.scout_notes, silent.dashboard_outdated])}`);
    const scoutSaid = await run({ mode: 'scan', framework_dir: '' }, { ...scoutOf({ dashboard_outdated: true, notes: 'Update the InferPilot checkout' }),
      ...dispatch(0) });
    const after = scoutSaid.calls.find((c) => c.key === 'director:report').ins;
    check(scoutSaid.calls.find((c) => c.key === 'dispatcher:dispatch').ins.dashboard_outdated === true
      && scoutSaid.result.dashboard_outdated === true && after.share_daily_report === false && after.dashboard_outdated === true
      && scoutSaid.result.next.say.includes('has no model support dashboard and was not shared'),
      `the scout's word stands, though the dispatcher did not repeat it: ${JSON.stringify([after.share_daily_report, after.dashboard_outdated])}`);
    check(String((scoutSaid.result.phases.find((p) => p.phase === 'Collect') || {}).summary).includes('model support dashboard: not made'),
      'the run\'s record says at Collect that no dashboard was made');
    // Also for a scan whose Dispatch then fails: its director is not told that a dashboard is there to write.
    const both = await run({ mode: 'scan', framework_dir: '' }, { ...scoutOf({ dashboard_outdated: true }), 'dispatcher:dispatch': () => null });
    const last = both.calls.find((c) => c.key === 'director:report').ins;
    check(both.result.status === 'blocked' && last.dashboard_outdated === true && last.share_daily_report === false,
      `a scan without a dashboard whose Dispatch failed: ${JSON.stringify([both.result.status, last.dashboard_outdated, last.share_daily_report])}`);
    const scoutDoc = readFileSync(path.join(INFERPILOT, 'roles', 'scout.md'), 'utf8').replace(/\s+/g, ' ');
    // A scan is not stopped because the shared reports could not be read, or because it cannot be told whose issue
    // is the last report: it goes on with what it has, and whether its report is to be scanned again is the user's
    // to judge. The scout has no word for not starting on that account.
    const lockOf = JSON.parse(/## Output contract[\s\S]*?```json\n([\s\S]*?)\n```/.exec(r.calls.find((c) => c.key === 'scout:collect').prompt)[1]).properties.lock;
    check(lockOf.enum.join() === 'acquired,busy,skipped' && !scoutDoc.includes('blocked') && !scoutDoc.includes('scan nothing')
      && scoutDoc.includes('the scan goes on with the reports under `exp_root` alone'),
    `a scan goes on without the shared reports: ${lockOf.enum}`);
    const answer = JSON.parse(/## Output contract[\s\S]*?```json\n([\s\S]*?)\n```/.exec(r.calls.find((c) => c.key === 'scout:collect').prompt)[1]);
    check(answer.properties.dashboard_outdated && answer.properties.dashboard_outdated.type === 'boolean' && answer.properties.notes,
      `the scout's answer has a place for it: ${Object.keys(answer.properties)}`);
    const directorDoc = readFileSync(path.join(INFERPILOT, 'roles', 'director.md'), 'utf8').replace(/\s+/g, ' ');
    const dispatcherDoc = readFileSync(path.join(INFERPILOT, 'roles', 'dispatcher.md'), 'utf8').replace(/\s+/g, ' ');
    check(directorDoc.includes('`scan` with `dashboard_outdated` true') && directorDoc.includes('share nothing, and do not write one into it')
      && dispatcherDoc.includes('return `dashboard_outdated: true`') && dispatcherDoc.includes('"dashboard_outdated": false')
      && dispatcherDoc.includes('Inputs: `candidates_path`, `model_support_path`, `scout_notes`, `dashboard_outdated`.')
      && dispatcherDoc.includes('When your `dashboard_outdated` is true') && scoutDoc.includes('return `dashboard_outdated: true`, and say so in `notes`')
      && scoutDoc.includes('"dashboard_outdated": false, "notes":'),
      'the roles do not say what a scan does whose checkout is too old for the dashboard');
    // A scan whose Dispatch failed still has the dashboard the scout made: the report is told.
    const failed = await run({ mode: 'scan', framework_dir: '' }, { 'dispatcher:dispatch': () => null });
    check(failed.result.status === 'blocked' && failed.calls.find((c) => c.key === 'director:report').ins.model_support_path === at
      && !('matrix_changes' in failed.result), `a failed Dispatch counted nothing: ${JSON.stringify(failed.result.matrix_changes)}`);
    const src = readFileSync(SCRIPT, 'utf8');
    const meta = src.slice(0, src.indexOf('\n};'));
    check(/mode=scan writes the day\\'s report[^.]*model support dashboard/.test(meta)
      && /title: 'Collect', detail: '[^']*model support dashboard/.test(meta) && /title: 'Dispatch', detail: '[^']*model support dashboard/.test(meta),
    'the tool description and the two scan phases Claude Code shows name the dashboard');
  }],
  ['scan: a report from the last 24 hours makes the run ask first; rescan=true scans again', async () => {
    const recent = (ins) => (ins.rescan
      ? { lock: 'acquired', run_dir: RUN, candidates_path: `${RUN}/candidates.json`, counts: { ci: 5, issues: 30, upstream: 40 } }
      : { lock: 'skipped', run_dir: '', candidates_path: '',
        recent: { at: '2026-11-09T01:12:00Z', url: 'https://github.com/At1a8/inferpilot/issues/3', run_dir: '' } });
    const asked = await run({ mode: 'scan' }, { 'scout:collect': recent });
    check(asked.result.status === 'needs_input' && asked.result.stopped_at === 'Collect' && eqList(asked.keys, ['scout:collect']),
      `asks before scanning again: ${asked.result.status}, calls ${asked.keys}`);
    check(asked.result.questions[0].field === 'rescan' && asked.result.questions[0].question.includes('issues/3'),
      'the question names the recent report');
    // The stop the control file last set goes with that rerun, as with any other: cleared while Collect ran, it is
    // not the one the scan started with.
    let collecting = false;
    const cleared = await run({ mode: 'scan', stop_after: 'Collect' }, { 'scout:collect': (ins) => {
      collecting = true;
      return recent(ins);
    } }, { control: () => (collecting ? { stop_after: '' } : {}) });
    check(cleared.result.status === 'needs_input' && cleared.result.next.rerun_with.answers.rescan === true
      && cleared.result.next.rerun_with.stop_after === '' && !('stop_after' in asked.result.next.rerun_with),
      `a stop cleared while Collect ran goes with the rescan: ${JSON.stringify(cleared.result.next.rerun_with)}, and none where none moved: ${
        JSON.stringify(asked.result.next.rerun_with)}`);
    const again = await run({ mode: 'scan', answers: { rescan: true } }, { 'scout:collect': recent });
    check(again.result.status === 'queued' && again.calls.find((c) => c.key === 'scout:collect').ins.rescan === true,
      `answers={"rescan": true} scans again: ${again.result.status}`);
    const vllm = [{ name: 'vllm', url: 'https://github.com/vllm-project/vllm' }];
    const more = await run({ mode: 'scan', upstream_repos: vllm });
    check(more.calls.find((c) => c.key === 'scout:collect').ins.upstream_repos[0].name === 'vllm', 'upstream_repos reach the scout');
  }],
  ['kernel: the default back end records hand-offs and runs nothing', async () => {
    const r = await run({ mode: 'feature', task: 't' }, withKernelHandoff('decode hot path'));
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(r.result.handoffs.length === 1 && r.result.handoffs[0].status === 'recorded', `handoffs ${JSON.stringify(r.result.handoffs)}`);
    check(!r.keys.some((k) => k.startsWith('kernel_liaison')) && !r.phases.includes('Kernel'), 'no liaison, no Kernel phase');
    check(r.calls.filter((c) => !c.key.startsWith('intake')).every((c) => c.ins.kernel_backend === 'none'), 'every role sees the back end');
  }],
  ['kernel: a command back end runs the hand-off through the liaison and the gain is integrated', async () => {
    const r = await run({ mode: 'feature', task: 't', ...CMD, gpu_ids: '3' }, withKernelHandoff('decode hot path'));
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases.slice(4, 8), ['Implement', 'Kernel', 'Implement', 'Verify']), `phases ${r.phases}`);
    const h = r.result.handoffs[0];
    check(h && h.id === 'K-WP1' && h.status === 'integrated', `handoff ${JSON.stringify(h)}`);
    const runCall = r.calls.find((c) => c.key === 'kernel_liaison:run');
    check(runCall && runCall.ins.task_dir === `${RUN}/kernel/K-WP1/task` && runCall.ins.kernel_backend_command.includes('{task_dir}')
      && String(runCall.ins.gpu_ids) === '3', `the liaison gets the task, the command and the GPUs: ${runCall && JSON.stringify(runCall.ins)}`);
    const col = r.calls.find((c) => c.key === 'kernel_liaison:collect');
    check(col && col.ins.backend_result.exit_code === 0, 'the run record reaches collect');
    check(r.result.done.map((d) => d.wp).includes('K-K-WP1'), 'integration package verified by the test engineer');
  }],
  ['kernel: the geak interface runs a GEAK checkout as an outside program through the liaison', async () => {
    const r = await run({ mode: 'feature', task: 't', kernel_backend: 'geak', kernel_backend_dir: '/opt/GEAK/', gpu_ids: '3' },
      withKernelHandoff('decode hot path'));
    check(r.result.status === 'ready_for_review' && r.result.handoffs[0].status === 'integrated', `status ${r.result.status}`);
    const pkg = r.calls.find((c) => c.key === 'kernel_liaison:package');
    check(pkg && pkg.ins.kernel_backend === 'geak' && pkg.ins.kernel_backend_dir === '/opt/GEAK', 'the package phase writes GEAK lane arguments');
    const runCall = r.calls.find((c) => c.key === 'kernel_liaison:run');
    check(runCall && runCall.ins.kernel_backend_command === 'node /opt/GEAK/interface/runtime/engine/run_workflow.mjs '
      + '/opt/GEAK/kernel_workflow/kernel_lane.js --args-file {task_dir}/lane_args.json --result-file {out_dir}/result.json',
    `the default GEAK command: ${runCall && runCall.ins.kernel_backend_command}`);
    const own = await run({ mode: 'feature', task: 't', kernel_backend: 'geak', kernel_backend_dir: '/opt/GEAK', kernel_backend_command: 'geak-lane {task_dir} {out_dir}' },
      withKernelHandoff('decode hot path'));
    check(own.calls.find((c) => c.key === 'kernel_liaison:run').ins.kernel_backend_command === 'geak-lane {task_dir} {out_dir}', 'a given command replaces it');
    const plain = await run({ mode: 'feature', task: 't', ...CMD }, withKernelHandoff('decode hot path'));
    check(plain.calls.every((c) => !c.ins.kernel_backend_dir), 'no GEAK path reaches a role unless geak is chosen');
  }],
  ['kernel: an integrated kernel that fails Verify goes back to the functional kernel and is retried once with the failing case', async () => {
    const r = await run({ mode: 'feature', task: 't', ...CMD, gpu_ids: '3' }, {
      ...withKernelHandoff('decode hot path'),
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, failures: [{ gate: 'G3' }] } : { all_pass: true, failures: [] }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'],
        counterexample: 'G3 needle at 128k: wrong token at step 7, bf16, TP4', summary: 'goes away with K-K-WP1 reverted' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const inv = r.calls.find((c) => c.key === 'investigator:investigate');
    const ik = inv ? inv.ins.integrated_kernels : [];
    check(ik.length === 1 && ik[0].handoff === 'K-WP1' && ik[0].commit === 'c_K-K-WP1', `the investigator sees the integrated kernel: ${JSON.stringify(ik)}`);
    const revert = r.calls.find((c) => c.key === 'implementer:rollback');
    check(revert && revert.ins.revert === 'c_K-K-WP1', `only the kernel's commit is reverted: ${revert && revert.ins.revert}`);
    const packages = r.calls.filter((c) => c.key === 'kernel_liaison:package');
    check(packages.length === 2 && String(packages[1].ins.handoff.counterexamples).includes('needle'), 'the retry carries the failing case');
    const h = r.result.handoffs[0];
    check(h.status === 'integrated' && h.retries === 1, `handoff ${JSON.stringify(h)}`);
    check(r.keys.filter((k) => k === 'verify_engineer:verify').length === 2, 'verified again after the retry');
  }],
  ['kernel: a kernel that fails Verify again after its retry is rejected; the functional kernel stays', async () => {
    const r = await run({ mode: 'feature', task: 't', ...CMD, gpu_ids: '3' }, {
      ...withKernelHandoff('decode hot path'),
      'verify_engineer:verify': (ins, n) => (n <= 2 ? { all_pass: false, failures: [{ gate: 'G3' }] } : { all_pass: true, failures: [] }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'G3 needle at 128k' }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const h = r.result.handoffs[0];
    check(h.status === 'rejected' && h.counterexamples.length === 2, `handoff ${JSON.stringify(h)}`);
    check(r.keys.filter((k) => k === 'kernel_liaison:package').length === 2, 'one retry only');
    check(r.keys.filter((k) => k === 'implementer:rollback').length === 2 && !r.result.done.some((d) => d.wp === 'K-K-WP1'),
      'both integrations reverted; the functional kernel stays');
    // The round after a revert measures the commit the branch is at, which is the revert: a commit of its own,
    // on no list of verified packages. G2's numbers are held to that commit, and not to the last package verified.
    const last = r.calls.filter((c) => c.key === 'verify_engineer:verify').pop();
    const reverts = r.calls.filter((c) => c.key === 'implementer:rollback').map((c) => c.ins.revert);
    check(reverts.length === 2 && reverts.every(Boolean) && !(last.ins.verified_work_packages || []).some((d) => d.commit === reverts[1]),
      `the reverted integration is off the verified list: ${JSON.stringify([reverts, last.ins.verified_work_packages])}`);
    const stale = await run({ mode: 'feature', task: 't', ...CMD, gpu_ids: '3' }, {
      ...withKernelHandoff('decode hot path'),
      'verify_engineer:verify': (ins, n) => (n <= 2 ? { all_pass: false, failures: [{ gate: 'G3' }] }
        : { all_pass: true, failures: [], g2: soundG2(ins) }), // the last package on the list, not the revert
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'G3 needle at 128k' }),
    });
    check(stale.result.status === 'blocked' && stale.result.stopped_at === 'Verify'
      && stale.result.phases.some((p) => p.phase === 'Verify' && /its scores are of c_\S+, and the commit under verification is revert_of_/.test(p.summary)),
      `scores of the last verified package are not those of the branch after a revert: ${stale.result.status} at ${stale.result.stopped_at}`);
    // The fixtures' own default answer follows the branch as well: given after the reverts, it names the revert.
    const byDefault = await run({ mode: 'feature', task: 't', ...CMD, gpu_ids: '3' }, {
      ...withKernelHandoff('decode hot path'),
      'verify_engineer:verify': (ins, n, head) => (n <= 2 ? { all_pass: false, failures: [{ gate: 'G3' }] } : DEFAULTS['verify_engineer:verify'](ins, n, head)),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'G3 needle at 128k' }),
    });
    check(byDefault.result.status === 'ready_for_review', `the default Verify answer after a revert is of the commit the branch is at: ${byDefault.result.status}`);
    // A revert that leaves the worktree clean and names no commit leaves the branch somewhere the run does not know:
    // the round after it cannot be placed, whatever commit its scores name, and is not accepted.
    const nowhere = await run({ mode: 'feature', task: 't', ...CMD, gpu_ids: '3' }, {
      ...withKernelHandoff('decode hot path'),
      'verify_engineer:verify': (ins, n) => (n <= 2 ? { all_pass: false, failures: [{ gate: 'G3' }] } : { all_pass: true, failures: [], g2: soundG2(ins) }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-WP1'], counterexample: 'G3 needle at 128k' }),
      'implementer:rollback': () => ({ wp: 'x', reset_to: '', clean: true }),
    });
    check(nowhere.result.status === 'blocked' && nowhere.result.stopped_at === 'Verify'
      && nowhere.result.phases.some((p) => p.phase === 'Verify' && p.summary.includes('the run does not know which commit the task branch is at')),
      `a round after a rollback that named no commit is not accepted: ${nowhere.result.status} at ${nowhere.result.stopped_at}`);
  }],
  ['kernel: a kernel_regression that names no integrated kernel stops', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': () => ({ all_pass: false, failures: [{ gate: 'G2' }] }),
      'investigator:investigate': () => ({ verdict: 'kernel_regression', kernel_handoffs: ['K-X'], counterexample: 'c' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Verify', `status ${r.result.status}`);
    check(!r.keys.includes('implementer:rollback'), 'nothing reverted');
  }],
  ['kernel: a hand-off raised by a fix reaches the Kernel phase', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'verify_engineer:verify': (ins, n) => (n === 1 ? { all_pass: false, failures: [{ gate: 'G2' }] } : { all_pass: true, failures: [] }),
      'investigator:investigate': () => ({ verdict: 'fix_needed', work_packages: [WP('FIX1', { kind: 'kernel' })] }),
      'implementer:implement': (ins) => ({ wp: ins.work_package.id, status: 'done', commit: `c_${ins.work_package.id}`, unit_test_cmd: 'pytest -q t.py',
        kernel_handoff: ins.work_package.id === 'FIX1' ? { op_spec_path: `${RUN}/handoffs/K-FIX1/op_spec.md`, reason: 'the fixed kernel is slow' } : null }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const h = r.result.handoffs.find((x) => x.id === 'K-FIX1');
    check(h && h.status === 'recorded', `the fix's hand-off reached the Kernel phase: ${JSON.stringify(h)}`);
  }],
  ['kernel: a failing back end does not block the task', async () => {
    const r = await run({ mode: 'feature', task: 't', ...CMD }, withKernelHandoff('FAIL'));
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(r.result.handoffs[0].status === 'failed', `handoff ${JSON.stringify(r.result.handoffs[0])}`);
    check(!r.result.done.some((d) => d.wp.startsWith('K-')), 'nothing integrated');
    const silent = await run({ mode: 'feature', task: 't', ...CMD }, { ...withKernelHandoff('decode hot path'), 'kernel_liaison:run': () => null });
    const col = silent.calls.find((c) => c.key === 'kernel_liaison:collect');
    check(silent.result.status === 'ready_for_review' && col && /did not run/.test(col.ins.backend_result.error),
      `a run that returns nothing is a back end that did not run: ${silent.result.status}`);
  }],
  ['kernel: a perf plan with only kernel hand-offs runs on the selected back end', async () => {
    const plan = { 'architect:perf_plan': () => ({ work_packages: [], handoffs: [{ id: 'O2', owner: 'kernel_workflow', spec_path: `${RUN}/handoffs/O2/op_spec.md` },
      { id: 'O3', owner: 'hyperloom' }], perf_claim: '-6% TPOT', gate_ok: true }) };
    const r = await run({ mode: 'perf', task: 'p', ...CMD }, plan);
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases, ['Setup', 'Profile', 'Plan', 'Kernel', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    const byId = Object.fromEntries(r.result.handoffs.map((h) => [h.id, h.status]));
    check(byId.O2 === 'integrated' && byId.O3 === 'recorded', `statuses ${JSON.stringify(byId)}`);
    const none = await run({ mode: 'perf', task: 'p', ...CMD },
      { ...plan, 'kernel_liaison:collect': () => ({ status: 'no_gain', speedup: 1.01, integrate_wp: null }) });
    check(none.result.status === 'no_gain' && none.result.stopped_at === 'Kernel', `no gain: ${none.result.status}`);
  }],
  ['kernel: back-end arguments are checked before anything starts', async () => {
    check(asks(await run({ mode: 'feature', task: 't', kernel_backend: 'triton-magic' }), 'kernel_backend'), 'unknown back end asked');
    check(asks(await run({ mode: 'feature', task: 't', kernel_backend: 'geak' }), 'kernel_backend_dir'), 'geak without its checkout asked');
    check(asks(await run({ mode: 'feature', task: 't', kernel_backend: 'command' }), 'kernel_backend_command'), 'command without a command asked');
  }],
  ['review: requested changes are implemented, verified, measured and reviewed again', async () => {
    const r = await run({ mode: 'feature', task: 't' }, {
      'reviewer:review': (ins, n) => (n === 1
        ? { verdict: 'changes_requested', findings: [{ severity: 'major', where: 'x.py:9', issue: 'breaks TP=8 with DP attention' },
          { severity: 'blocker', where: 'x.py:40', issue: 'fast path only for batch 64', hack: 'P7' }],
          work_packages: [WP('R1')], review_path: `${RUN}/review.md` }
        : { verdict: 'approve', findings: [], review_path: `${RUN}/review.md` }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    check(eqList(r.phases.slice(6), ['Performance', 'Review', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report']), `phases ${r.phases}`);
    check(r.result.done.map((d) => d.wp).includes('R1'), 'the review fix passed the test engineer');
    const second = r.calls.filter((c) => c.key === 'reviewer:review')[1];
    check(second && second.ins.round === 1, 'the second review knows its round');
  }],
  ['review: a blocked review, or an approval with a blocker, stops before the PR', async () => {
    const blocked = await run({ mode: 'ci', task: 'c' }, {
      'reviewer:review': () => ({ verdict: 'blocked', findings: [{ severity: 'blocker', issue: 'changes a shared CUDA path' }], review_path: `${RUN}/review.md` }),
    });
    check(blocked.result.status === 'blocked' && blocked.result.stopped_at === 'Review', `blocked: ${blocked.result.status} at ${blocked.result.stopped_at}`);
    check(!blocked.keys.includes('pr_engineer:pr'), 'no PR after a blocked review');
    const odd = await run({ mode: 'ci', task: 'c' }, {
      'reviewer:review': () => ({ verdict: 'approve', findings: [{ severity: 'blocker', issue: 'x' }], review_path: `${RUN}/review.md` }),
    });
    check(odd.result.status === 'blocked' && odd.result.stopped_at === 'Review', 'an approval with a blocker is not an approval');
  }],
  ['review: the review rounds are bounded', async () => {
    const r = await run({ mode: 'ci', task: 'c', max_review_rounds: 1 }, {
      'reviewer:review': (ins, n) => ({ verdict: 'changes_requested', findings: [{ severity: 'major', issue: 'again' }],
        work_packages: [WP(`R${n}`)], review_path: `${RUN}/review.md` }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Review', `status ${r.result.status}`);
    check(r.keys.filter((k) => k === 'reviewer:review').length === 2, 'max_review_rounds + 1 reviews');
  }],
  ['review: review_model reaches the reviewer only', async () => {
    const r = await run({ mode: 'ci', task: 'c', review_model: 'another-model' });
    const reviews = r.calls.filter((c) => c.key === 'reviewer:review');
    check(reviews.length === 1 && reviews.every((c) => c.model === 'another-model'), `reviewer model: ${reviews.map((c) => c.model)}`);
    check(r.calls.filter((c) => c.key !== 'reviewer:review').every((c) => !c.model), 'the other roles keep the session model');
  }],
  ['perf: a workload and a model are required', async () => {
    check(asks(await run({ mode: 'perf', task: 'p', workload: '' }), 'workload'), 'perf without a workload asked');
    check(asks(await run({ mode: 'perf', task: 'p', model_path: '' }), 'model_path'), 'perf without a model asked');
    check(asks(await run({ mode: 'feature', task: 't', model_path: '' }), 'model_path'), 'feature without a model asked');
    check(asks(await run({ mode: 'feature', task: 't', server_script: '' }), 'server_script'), 'feature without a server script asked');
    check(asks(await run({ mode: 'perf', task: 'p', client_script: '' }), 'client_script'), 'perf without a client script asked');
    check(asks(await run({ mode: 'feature', task: 't', workload: '{"isl":8000}', client_script: '' }), 'client_script'),
      'a feature with a workload but no client script asked');
    check(asks(await run({ mode: 'feature', task: 't', client_script: '' }), 'client_script'),
      'and a feature without a workload: G5 measures every feature, so each names the client that measures');
    const plain = await run({ mode: 'feature', task: 't' });
    const setupIns = plain.calls.find((c) => c.key === 'director:setup');
    check(setupIns && setupIns.ins.server_script === '/s/server.sh' && setupIns.ins.client_script === '/s/client.sh',
      'the server and the client scripts reach the roles');
  }],
  ['feature: InferPilot\'s templates run only where the user took them, and its client never stands for the source\'s gain', async () => {
    const question = (r, field) => (r.result.questions || []).find((q) => q.field === field) || {};
    const none = await run({ mode: 'feature', task: 't', workload: '{"isl":8000}', server_script: '', client_script: '' });
    check(asks(none, 'server_script') && eqList(question(none, 'server_script').options, ['template'])
      && eqList(question(none, 'client_script').options, ['template'])
      && /never stands for the gain of the feature's source: on it G5 judges only that the feature is no slower/.test(question(none, 'client_script').question),
      `the questions offer the templates, the client's as no claim of the source's gain: ${JSON.stringify(none.result.questions)}`);
    // InferPilot's client runs the task's workload: without one G5 would judge the feature on lengths nobody chose.
    const bare = await run({ mode: 'feature', task: 't', client_script: 'template' });
    check(asks(bare, 'workload') && eqList((bare.result.questions || []).map((q) => q.field), ['workload']),
      `a feature that takes InferPilot's client without a workload is asked for the workload: ${JSON.stringify((bare.result.questions || []).map((q) => q.field))}`);
    const rendered = { server_script: `${RUN}/scripts/server.sh`, client_script: `${RUN}/scripts/perf.sh`,
      accuracy_script: `${RUN}/scripts/accuracy.sh` };
    const setup = (out) => ({ 'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'pass', branch: 'inferpilot/task',
      worktree: `${RUN}/wt`, gpu_ids: '0,1', ...BASELINE, ...out }) });
    const whole = '{"isl":8000,"osl":1000,"conc":32}';
    const took = await run({ mode: 'feature', task: 't', workload: whole, server_script: 'template', client_script: 'template',
      harness: { CONTEXT_LENGTH: 8192 } }, setup(rendered));
    const setupIns = took.calls.find((c) => c.key === 'director:setup');
    check(setupIns && setupIns.ins.server_script === 'template' && setupIns.ins.client_script === 'template'
      && (typeof setupIns.ins.harness === 'string' ? JSON.parse(setupIns.ins.harness) : setupIns.ins.harness || {}).CONTEXT_LENGTH === 8192,
      `Setup renders what the user took, with the task's values: ${JSON.stringify(setupIns && setupIns.ins.harness)}`);
    const perf = took.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(took.result.status === 'ready_for_review' && perf && perf.ins.server_script === rendered.server_script
      && perf.ins.client_script === rendered.client_script && perf.ins.accuracy_script === rendered.accuracy_script
      && /^no gain is claimed: no slower than the baseline/.test(perf.ins.claim),
      `the rendered scripts reach the performance engineer, and on InferPilot's client G5 judges no slowdown, not the spec's gain: ${
        took.result.status}, claim ${perf && perf.ins.claim}`);
    const own = await run({ mode: 'feature', task: 't', accuracy_script: '/s/accuracy.sh' }, setup(rendered));
    const ownIns = own.calls.find((c) => c.key === 'verify_engineer:verify');
    check(ownIns && ownIns.ins.server_script === '/s/server.sh' && ownIns.ins.client_script === '/s/client.sh'
      && ownIns.ins.accuracy_script === '/s/accuracy.sh', 'the task\'s own scripts win over rendered ones');
    const unrendered = await run({ mode: 'feature', task: 't', server_script: 'template' }, setup({}));
    check(unrendered.result.status === 'blocked' && unrendered.result.stopped_at === 'Setup'
      && !unrendered.keys.includes('director:spec'), `a template Setup did not render stops the run: ${unrendered.result.status}`);
    const noAccuracy = await run({ mode: 'feature', task: 't' }, setup({}));
    check(noAccuracy.result.status === 'blocked' && noAccuracy.result.stopped_at === 'Setup'
      && /no accuracy script/.test(JSON.stringify(noAccuracy.result.phases)), `no accuracy script stops the run at Setup: ${noAccuracy.result.status}`);
    // The whole of the load is the task's: what a workload leaves out is asked for, and what harness gives counts.
    const part = await run({ mode: 'feature', task: 't', client_script: 'template', workload: '{"isl":8000}' });
    const pq = (part.result.questions || []).find((q) => q.field === 'workload') || {};
    check(asks(part, 'workload') && /gives no output length and no concurrency for it/.test(pq.why || ''),
      `a workload that gives only its input length is asked for again, and the question says what it lacks: ${JSON.stringify(pq.why)}`);
    const again = (part.result.next || {}).rerun_with || {};
    check(again.workload === '' && 'workload' in (again.answers || {}),
      `the answer takes the place of the part the task gave, which would otherwise win over it: ${JSON.stringify(again)}`);
    const answered = await run({ mode: 'feature', task: 't', client_script: 'template', workload: '{"isl":8000}', ...again,
      answers: { workload: whole } }, setup(rendered));
    check(answered.result.status !== 'needs_input' && answered.result.task_def.workload === whole,
      `and with the answer the run starts on it: ${answered.result.status}, ${JSON.stringify(answered.result.task_def.workload)}`);
    const byHarness = await run({ mode: 'feature', task: 't', client_script: 'template', workload: '{"isl":8000}',
      harness: { OSL: 256, CONCURRENCY: 1 } }, setup(rendered));
    check(byHarness.result.status !== 'needs_input', `a length and a concurrency the task gives in harness count: ${byHarness.result.status}`);
    const words = await run({ mode: 'feature', task: 't', client_script: 'template', workload: '8k in, 1k out, c64' }, setup(rendered));
    check(words.result.status !== 'needs_input', `a workload in words is the director's to turn into the three: ${words.result.status}`);
    const ownClient = await run({ mode: 'feature', task: 't', workload: '{"isl":8000}' });
    check(ownClient.result.status !== 'needs_input', `the task's own client runs what it runs, whatever the workload names: ${ownClient.result.status}`);
    const gap = await run({ mode: 'feature', task: 't', workload: whole, client_script: 'template' }, {
      ...setup(rendered),
      'director:spec': () => ({ spec_path: `${RUN}/feature_spec.md`, gates_measurable: true, perf_claim: '+30% output tok/s',
        workload_gap: "vLLM's PR measured 256-token answers at concurrency 1; the task's workload is 8k in." }),
    });
    check(gap.result.status === 'needs_input' && gap.result.stopped_at === 'Spec' && !gap.keys.includes('analyst:recon'),
      `InferPilot's client on the task's workload still asks for the source's scenarios: ${gap.result.status} at ${gap.result.stopped_at}`);
  }],
  ['perf: a perf task may take InferPilot\'s templates, and its numbers on them count', async () => {
    const question = (r, field) => (r.result.questions || []).find((q) => q.field === field) || {};
    const none = await run({ mode: 'perf', task: 'p', server_script: '', client_script: '' });
    check(asks(none, 'server_script') && eqList(question(none, 'server_script').options, ['template'])
      && eqList(question(none, 'client_script').options, ['template'])
      && !/never stands for/.test(question(none, 'client_script').question),
      `both questions offer the templates, the client's with no caveat: ${JSON.stringify(none.result.questions)}`);
    const r = await run({ mode: 'perf', task: 'p', server_script: 'template', client_script: 'template' }, {
      'director:setup': () => ({ lock: 'acquired', run_dir: RUN, baseline_status: 'pass', branch: 'inferpilot/task', worktree: `${RUN}/wt`,
        gpu_ids: '0,1', ...BASELINE, server_script: `${RUN}/scripts/server.sh`, client_script: `${RUN}/scripts/perf.sh`,
        accuracy_script: `${RUN}/scripts/accuracy.sh` }),
    });
    const perf = r.calls.find((c) => c.key === 'perf_engineer:perf_eval');
    check(r.result.status === 'ready_for_review' && perf && perf.ins.server_script === `${RUN}/scripts/server.sh`
      && perf.ins.client_script === `${RUN}/scripts/perf.sh` && perf.ins.claim,
      `on InferPilot's server and client, the planned gain is the claim: ${r.result.status}, ${JSON.stringify(perf && perf.ins.claim)}`);
    // InferPilot's client runs the whole of the task's workload: what it leaves out is asked for, never the template's own.
    const part = await run({ mode: 'perf', task: 'p', client_script: 'template', workload: '{"isl":8000,"osl":1000}' });
    const pq = (part.result.questions || []).find((q) => q.field === 'workload') || {};
    check(asks(part, 'workload') && eqList((part.result.questions || []).map((q) => q.field), ['workload'])
      && /gives no concurrency for it/.test(pq.why || ''),
    `a perf task that takes InferPilot's client with a part of its workload is asked for the rest: ${JSON.stringify(pq.why)}`);
    const own = await run({ mode: 'perf', task: 'p', workload: '{"isl":8000,"osl":1000}' });
    check(own.result.status !== 'needs_input', `with its own client the workload is as the task gives it: ${own.result.status}`);
  }],
  ['perf: a profile of the wrong path stops before any plan', async () => {
    const r = await run({ mode: 'perf', task: 'p' }, {
      'perf_engineer:profile': () => ({ analysis_path: `${RUN}/perf_analysis.md`, path_ok: false,
        path_evidence: 'intended aiter attention, the log shows the triton fallback', opportunities: [] }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Profile', `status ${r.result.status}`);
    check(!r.keys.includes('architect:perf_plan'), 'no plan from an untrusted profile');
  }],
  ['perf: a measurement off the fixed workload is not evidence and drops nothing', async () => {
    const r = await run({ mode: 'perf', task: 'p' }, {
      'perf_engineer:perf_eval': () => ({ claim_reproduced: false, held_out_ok: true, guards_ok: true, workload_unchanged: false, path_ok: true, summary: 'c64 dropped' }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Performance', `status ${r.result.status}`);
    check(!r.keys.includes('implementer:rollback'), 'an untrusted measurement rolls nothing back');
  }],
  ['routes: the route each mode logs is what its straight path walks, and what both READMEs list', async () => {
    // A README's Modes table, the one whose header begins "| Mode |" ("| 模式 |"): per mode, each step of its
    // Phases column by name, and whether it runs only when it applies, "(Kernel)".
    const table = (file) => {
      const out = {};
      const lines = readFileSync(path.join(INFERPILOT, file), 'utf8').split('\n');
      for (let k = lines.findIndex((l) => /^\| (Mode|模式) \|/.test(l)) + 2; k > 1 && lines[k] && lines[k].startsWith('|'); k++) {
        const [, mode, , phases] = lines[k].split('|').map((c) => c.trim());
        out[mode.replace(/`/g, '')] = phases.split('→').map((t) => t.trim())
          .map((step) => ({ name: (/[A-Za-z]+/.exec(step) || [''])[0], optional: /^[(（]/.test(step) }));
      }
      return out;
    };
    const en = table('README.md');
    const zh = table('README.zh-CN.md');
    const always = (steps) => (steps || []).filter((s) => !s.optional).map((s) => s.name);
    const modes = JSON.parse((/^const MODES = (\[[^\]]*\]);/m.exec(readFileSync(SCRIPT, 'utf8')) || [, '[]'])[1].replace(/'/g, '"'));
    check(eqList(Object.keys(en), modes) && eqList(Object.keys(zh), modes), `MODES ${modes} | README.md ${Object.keys(en)} | README.zh-CN.md ${Object.keys(zh)}`);
    for (const mode of modes) {
      check(JSON.stringify(en[mode]) === JSON.stringify(zh[mode]), `${mode}: the two READMEs list other steps: ${JSON.stringify(en[mode])} | ${JSON.stringify(zh[mode])}`);
    }
    const straight = {
      feature: { mode: 'feature', task: 'port HiSparse V2 to DeepSeek-V4.1' },
      issue: { mode: 'issue', task: 'https://github.com/sgl-project/sglang/issues/38849' },
      ci: { mode: 'ci', task: 'tracker cluster _check ImportError' },
      perf: { mode: 'perf', task: 'p', apply_prs: ['#46329'] },
      scan: { mode: 'scan', framework_dir: '' },
    };
    for (const mode of modes) check(straight[mode], `${mode}: the routes check has no straight path for it`);
    for (const [mode, args] of Object.entries(straight)) {
      const r = await run(args);
      check(r.route.length >= 3 && eqList(r.route, r.phases), `${mode}: route ${r.route} | walked ${r.phases}`);
      check(eqList(always(en[mode]), r.route), `${mode}: README.md lists ${always(en[mode])} | route ${r.route}`);
    }
  }],
  ['roles: every role and PHASE inferpilot.js calls is documented', async () => {
    const src = readFileSync(SCRIPT, 'utf8');
    const sites = [...src.matchAll(CALL_SITE)].map((m) => [m[1], m[2]]);
    check(sites.length >= 20, `found ${sites.length} call sites`);
    for (const [role, ph] of sites) {
      const f = path.join(INFERPILOT, 'roles', `${role}.md`);
      const doc = existsSync(f) ? readFileSync(f, 'utf8') : '';
      check(phaseSection(doc, ph), `roles/${role}.md documents PHASE=${ph}`);
      check(DEFAULTS[`${role}:${ph}`] !== undefined, `dry run scripts an answer for ${role}:${ph}`);
    }
  }],
  ['roles: every knowledge file, template and script a role names exists', async () => {
    const refs = new Set();
    for (const f of readdirSync(path.join(INFERPILOT, 'roles'))) {
      const text = readFileSync(path.join(INFERPILOT, 'roles', f), 'utf8');
      for (const m of text.matchAll(/`((?:knowledge|templates|scripts)\/[A-Za-z0-9_./-]+\.(?:md|py|sh))`/g)) refs.add(m[1]);
    }
    check(refs.size >= 20, `found ${refs.size} references`);
    for (const ref of refs) check(existsSync(path.join(INFERPILOT, ref)), `${ref} exists`);
  }],
  ['skills: every role in the framework-skills index reads it', async () => {
    const index = readFileSync(path.join(INFERPILOT, 'knowledge', 'frameworks', 'sglang', 'skills.md'), 'utf8');
    const roles = [...new Set([...index.matchAll(/^\| ([a-z_]+) \| [a-z_, ]+ \|/gm)].map((m) => m[1]))].filter((r) => r !== 'role');
    check(roles.length >= 10, `index rows for ${roles.length} roles`);
    for (const role of roles) {
      const f = path.join(INFERPILOT, 'roles', `${role}.md`);
      check(existsSync(f) && readFileSync(f, 'utf8').includes('frameworks/<framework>/skills.md'), `roles/${role}.md points to the index`);
    }
  }],
  ['schemas: a malformed answer is rejected and the run stops cleanly', async () => {
    const r = await run({ mode: 'issue', task: 'i' }, {
      'issue_triager:triage': () => ({ priority: 'P5', action: 'maybe', triage_path: `${RUN}/t.md` }),
    });
    check(r.result.status === 'blocked' && r.result.stopped_at === 'Triage', `status ${r.result.status}`);
  }],
  ['arguments: an invalid or incomplete definition comes back as questions', async () => {
    check(asks(await run({ mode: 'magic', task: 't' }), 'mode'), 'unknown mode asked');
    check(asks(await run({ mode: 'issue' }), 'task'), 'missing task asked');
    check(asks(await run({ mode: 'issue', task: 't', framework: 'vllm', framework_dir: '' }), 'framework_dir'), 'missing checkout asked');
    const notAWord = await run({ mode: 'issue', task: 't', client_script: '/s/client.sh', stress: 'yes' });
    check(asks(notAWord, 'stress') && (notAWord.result.questions || []).filter((q) => q.field === 'stress').length === 1,
      'a gate field that is neither true nor false is asked about, once, not read as off');
    check(asks(await run({ mode: 'feature', task: 't', stress: 1 }), 'stress'), 'the same for a number');
    const perfClient = await run({ mode: 'perf', task: 'p', stress: 'true', client_script: '' });
    check((perfClient.result.questions || []).filter((q) => q.field === 'client_script').length === 1, 'G3 without the client it runs: asked once where the mode asks too');
    const g3 = await run({ mode: 'issue', task: 't', stress: 'True', server_script: '/s/server.sh', client_script: '/s/client.sh' });
    const g3verify = g3.calls.find((c) => c.key === 'verify_engineer:verify');
    check(g3.result.status !== 'needs_input' && g3verify && g3verify.ins.stress === true,
      `true as a word in any case starts the run with the gate on: ${g3.result.status}`);
    const g3off = await run({ mode: 'issue', task: 't', stress: 'False' });
    const g3offVerify = g3off.calls.find((c) => c.key === 'verify_engineer:verify');
    check(g3off.result.status !== 'needs_input' && g3offVerify && g3offVerify.ins.stress === false,
      `and false as a word starts it with the gate off: ${g3off.result.status}`);
    // The gate reads its field as the check of the definition does. Blanks around the word change nothing: a word
    // the check lets through and the gate reads as off would leave G3 out without a question.
    for (const [value, want] of [[' true ', true], ['\ttrue\n', true], ['TRUE', true], [' False ', false], [true, true], [false, false]]) {
      const r = await run({ mode: 'issue', task: 't', stress: value, server_script: '/s/server.sh' });
      const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
      check(r.result.status !== 'needs_input' && v && v.ins.stress === want,
        `${JSON.stringify(value)} is ${want} for the check and for the gate alike: ${r.result.status}, stress ${v && v.ins.stress}`);
    }
    // So for the questions that follow from the gate: an issue with the gate on names its server.
    const padded = await run({ mode: 'issue', task: 't', stress: ' true ' });
    check(asks(padded, 'server_script') && !asks(padded, 'stress'), `" true " turns the gate on for the questions too: ${(padded.result.questions || []).map((q) => q.field)}`);
    // A value that only reads "true" once it is made a string (a list, an object) is no word of the user's, and
    // neither is a number: each is asked about, and turns nothing on.
    for (const value of [['true'], { on: true }, 'yes', 1, 0, '  ', 'true false']) {
      const r = await run({ mode: 'issue', task: 't', stress: value, server_script: '/s/server.sh' });
      check(asks(r, 'stress') && (r.result.questions || []).filter((q) => q.field === 'stress').length === 1,
        `${JSON.stringify(value)} is no word on the gate, and is asked about: ${r.result.status}`);
    }
    const image = await run({ mode: 'issue', task: 't', framework_dir: '' });
    const setupIns = image.calls.find((c) => c.key === 'director:setup').ins;
    check(setupIns.framework_dir === '/sgl-workspace/sglang', `sglang defaults to the image's checkout: ${setupIns.framework_dir}`);
    check(asks(await run({ mode: 'issue', task: 't', resume_from: 'implement', run_dir: RUN }), 'resume_from'), 'resume outside feature asked');
    for (const mode of ['issue', 'ci']) {
      const fix = await run({ mode, task: 't', resume_from: 'verify', run_dir: RUN });
      const dropped = (fix.result.questions || []).find((q) => q.field === 'resume_from') || {};
      check(asks(fix, 'resume_from') && dropped.question === `A run of mode=${mode} has nothing to resume: drop resume_from?` && eqList(dropped.options, [])
        && String(dropped.why).includes('verify (feature, perf) runs Verify again'),
        `a run of mode=${mode} is not resumed from Verify: it is asked, and starts nothing: ${JSON.stringify(dropped)}`);
    }
    const unresumed = await run({ mode: 'scan', resume_from: 'verify', run_dir: RUN });
    const drop = (unresumed.result.questions || []).find((q) => q.field === 'resume_from') || {};
    check(asks(unresumed, 'resume_from') && drop.question === 'A run of mode=scan has nothing to resume: drop resume_from?' && eqList(drop.options, [])
      && String(drop.why).startsWith('implement (feature) continues an approved design; verify (feature, ')
      && String(drop.why).endsWith('perf) runs Verify again on the commit a run verified in Implement'),
      `a scan has nothing to resume, and the question says which runs are resumed from what: ${JSON.stringify(drop)}`);
    const elsewhere = await run({ mode: 'feature', task: 't', resume_from: 'review', run_dir: RUN });
    const which = (elsewhere.result.questions || []).find((q) => q.field === 'resume_from') || {};
    check(asks(elsewhere, 'resume_from') && which.question === 'resume_from in mode=feature supports "implement" and "verify": which, or drop it?'
      && eqList(which.options, ['implement', 'verify']), `a phase a feature is not resumed from is asked about, with the ones it is: ${JSON.stringify(which)}`);
    check(asks(await run({ mode: 'feature', task: 't', resume_from: 'verify' }), 'run_dir'), 'resume_from verify without its run directory asked');
    check(asks(await run({ mode: 'perf', task: 'p', resume_from: 'implement', run_dir: RUN }), 'resume_from'), 'a perf run is resumed from Verify alone');
    let msg = '';
    try { await run({ mode: 'issue', task: 't', inferpilot_dir: '' }); } catch (e) { msg = e.message; }
    check(msg.includes('args.inferpilot_dir is required'), `no InferPilot checkout is still an error: ${msg}`);
  }],
  ['arguments: with stress on the task names the server and the client G3 keeps up, and no template is offered for either', async () => {
    const fields = (r) => (r.result.questions || []).map((q) => q.field);
    const offers = (r) => (r.result.questions || []).filter((q) => (q.options || []).includes('template') || /template/i.test(q.question));
    const none = await run({ mode: 'issue', task: 't', stress: true, client_script: '' });
    check(asks(none, 'server_script') && asks(none, 'client_script') && fields(none).length === 2,
      `an issue with neither is asked for both, and for nothing else: ${fields(none)}`);
    // An issue that stops before its fix has nothing for G5 to measure: the client is asked for on G3's account alone.
    const early = await run({ mode: 'issue', task: 't', stress: true, client_script: '', stop_after: 'Reproduce' });
    const eq = (early.result.questions || []).find((q) => q.field === 'client_script') || {};
    check(eqList(fields(early), ['server_script', 'client_script']) && /G3 keeps up for more than 48 hours/.test(eq.question || '')
      && !/G5/.test(`${eq.question} ${eq.why}`), `before the fix, on G3's account alone: ${JSON.stringify(eq)}`);
    check(offers(none).length === 0, `neither question offers a template: ${JSON.stringify(offers(none).map((q) => q.field))}`);
    const ci = await run({ mode: 'ci', task: 'c', stress: 'true', client_script: '/s/client.sh' });
    check(asks(ci, 'server_script') && eqList(fields(ci), ['server_script']), `a ci task is asked for the one it lacks: ${fields(ci)}`);
    // A feature is asked for both scripts by its mode, stress on or off (G5 measures every feature): G3 adds no question.
    const feature = await run({ mode: 'feature', task: 't', stress: true, client_script: '' });
    check(asks(feature, 'client_script') && eqList(fields(feature), ['client_script']) && offers(feature).length === 1,
      `a feature is asked for its client once, by its mode, as with stress off: ${fields(feature)}`);
    const noServer = await run({ mode: 'feature', task: 't', stress: true, server_script: '', client_script: '/s/client.sh' });
    check(fields(noServer).filter((f) => f === 'server_script').length === 1, `the server is asked once where the mode asks too: ${fields(noServer)}`);
    const off = await run({ mode: 'issue', task: 't', stress: false });
    check(off.result.status !== 'needs_input', `with stress off an issue names neither: ${off.result.status}`);
    // G3 is one test, the client kept up: a task that names its server and its client is asked for nothing more,
    // in any mode. There is no long-context test beside the load, and no script to name for one.
    for (const mode of ['feature', 'issue', 'ci', 'perf']) {
      const bare = await run({ mode, task: 't', stress: true, server_script: '/s/server.sh' });
      check(bare.result.status !== 'needs_input' && !bare.lines.some((l) => /long_context_script/.test(l)),
        `${mode}: with stress on, its server and its client, nothing is asked: ${fields(bare)}`);
    }
    // InferPilot's client, named by the task all the same, runs the task's workload: never lengths and a concurrency of its own.
    const tpl = await run({ mode: 'issue', task: 't', stress: true, server_script: '/s/server.sh', client_script: 'template' });
    check(asks(tpl, 'workload') && eqList(fields(tpl), ['workload']), `the template named without a workload: the workload is asked for: ${fields(tpl)}`);
    const tplFeature = await run({ mode: 'feature', task: 't', stress: true, client_script: 'Template' });
    check(asks(tplFeature, 'workload') && eqList(fields(tplFeature), ['workload']), `the same for a feature, asked once: ${fields(tplFeature)}`);
    const tplPart = await run({ mode: 'ci', task: 'c', stress: true, server_script: '/s/server.sh', client_script: 'template',
      workload: '{"conc":64}' });
    check(asks(tplPart, 'workload') && eqList(fields(tplPart), ['workload']),
      `and a workload that names only a part of the load is asked for again: ${fields(tplPart)}`);
    const rendered = { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), client_script: `${RUN}/scripts/perf.sh` }) };
    const load = await run({ mode: 'issue', task: 't', stress: true, server_script: '/s/server.sh', client_script: 'template',
      workload: '{"isl":8192,"osl":1024,"conc":64}' }, rendered);
    const ve = load.calls.find((c) => c.key === 'verify_engineer:verify');
    check(load.result.status !== 'needs_input' && ve && ve.ins.stress === true && ve.ins.client_script === `${RUN}/scripts/perf.sh`
      && ve.ins.server_script === '/s/server.sh',
      `with its workload the run starts, on the task's server and the rendered client: ${load.result.status} ${ve && ve.ins.client_script}`);
    const plain = await run({ mode: 'issue', task: 't', client_script: 'template', stop_after: 'Reproduce' }, rendered);
    check(plain.result.status !== 'needs_input',
      `without stress, and stopping before its fix, a task that names the template is asked nothing more: ${plain.result.status}`);
  }],
  ['arguments: an output_script that names no script is asked about before anything runs, so that the answer can take its place', async () => {
    const fields = (r) => (r.result.questions || []).map((q) => q.field);
    for (const mode of ['issue', 'ci']) {
      for (const value of ['template', '   ']) {
        const r = await run({ mode, task: 't', output_script: value });
        const q = (r.result.questions || []).find((x) => x.field === 'output_script') || {};
        check(asks(r, 'output_script') && eqList(fields(r), ['output_script']) && /names no script/.test(q.why || '')
          && /InferPilot has no template for it/.test(q.question || ''),
          `${mode}: ${JSON.stringify(value)} names no script, and InferPilot has no template for one: ${fields(r)} ${JSON.stringify(q.why)}`);
        // The value the run could not use is cleared for the next run: left there, it would win over the answer.
        const again = (r.result.next || {}).rerun_with || {};
        check(again.output_script === '' && 'output_script' in (again.answers || {}), `${mode}: and it is cleared for the next run: ${JSON.stringify(again)}`);
        const answered = await run({ mode, task: 't', output_script: value, ...again, answers: { output_script: '/s/outputs.sh' } });
        const ve = answered.calls.find((c) => c.key === 'verify_engineer:verify');
        check(answered.result.status === 'ready_for_review' && ve && ve.ins.output_script === '/s/outputs.sh',
          `${mode}: with the answer the run starts on the script the user named: ${answered.result.status}, ${ve && ve.ins.output_script}`);
        // A model that answers text questions needs none: the question left unanswered, the run starts.
        const left = await run({ mode, task: 't', output_script: value, ...again });
        check(left.result.status === 'ready_for_review', `${mode}: left unanswered, the run starts without one: ${left.result.status}`);
      }
      const named = await run({ mode, task: 't', output_script: '/s/outputs.sh' });
      check(named.result.status === 'ready_for_review', `${mode}: a task that names its script is asked nothing: ${named.result.status}`);
    }
    // A feature or a perf task measures gsm8k from its baseline on, and reads no such script: nothing is asked of it.
    const feature = await run({ mode: 'feature', task: 't', output_script: 'template' });
    check(feature.result.status !== 'needs_input', `a feature task is not asked about it: ${feature.result.status}`);
    const noText = await run({ mode: 'feature', task: 't' }, { 'director:setup': () => ({ ...DEFAULTS['director:setup'](), text_model: false }) });
    check(noText.result.status === 'ready_for_review', `nor does what Setup says of the model stop a feature: ${noText.result.status}`);
    // Nor is it asked what its model is: the user's word on that (text_model) is for a fix, whatever value it has.
    const word = await run({ mode: 'feature', task: 't', text_model: 'yes' });
    check(word.result.status === 'ready_for_review', `a feature task is not asked what its model is: ${word.result.status}`);
  }],
  ['arguments: long_context, stability and long_context_script, the fields of the two gates G3 was, are no fields: a definition that still sets one is read without it', async () => {
    // Long context (the earlier G3) and stability (the earlier G4) are one test, which one field turns on: stress.
    // Their fields went with them, and the script of the long-context test too. Nothing reads one: it asks
    // nothing, turns nothing on, reaches no role, and is no part of the definition the run records or hands on.
    const fields = (r) => (r.result.questions || []).map((q) => q.field);
    const SCRIPTS = { server_script: '/s/server.sh', client_script: '/s/client.sh' };
    const OLD = /long_context|stability/;
    const old = { long_context: true, stability: 'true', long_context_script: '/s/niah.sh', answers: { stability: true, long_context_script: '/s/niah.sh' } };
    for (const mode of ['feature', 'issue', 'ci', 'perf']) {
      for (const [stress, want] of [[undefined, false], [true, true], ['false', false]]) {
        const r = await run({ mode, task: 't', ...SCRIPTS, ...old, ...(stress === undefined ? {} : { stress }) });
        const ve = r.calls.find((c) => c.key === 'verify_engineer:verify');
        check(r.result.status !== 'needs_input' && ve && ve.ins.stress === want,
          `${mode}, stress ${JSON.stringify(stress)}: the old fields ask nothing and turn nothing on: ${r.result.status} ${fields(r)}, stress ${ve && ve.ins.stress}`);
        check(r.calls.every((c) => !Object.keys(c.ins).some((k) => OLD.test(k))) && !Object.keys(r.result.task_def).some((k) => OLD.test(k))
          && !(r.result.assumptions || []).some((a) => OLD.test(a)) && !r.lines.some((l) => /^\[inferpilot\] /.test(l) && OLD.test(l)),
          `${mode}, stress ${JSON.stringify(stress)}: no role, no record and no line of the run has an old field: ${JSON.stringify(r.result.task_def)}`);
      }
    }
    // Nor does a run that stops at its questions hand one on, or one the Intake returns reach the definition.
    const asked = await run({ mode: 'feature', task: 't', model_path: '', ...old });
    const again = (asked.result.next || {}).rerun_with || {};
    check(asked.result.status === 'needs_input' && !fields(asked).includes('stress') && !Object.keys(again).some((k) => OLD.test(k))
      && !Object.keys(again.answers || {}).some((k) => OLD.test(k)),
      `a run that asks for something else asks nothing of the old fields, and hands none on: ${fields(asked)}, ${JSON.stringify(again)}`);
    const returned = await run({ request: 'port this PR', mode: 'feature', task: 't' }, {
      'intake:define': () => ({ status: 'ready', questions: [], task_def: { mode: 'feature', task: 't', stability: true, long_context: true, long_context_script: '/s/niah.sh' } }),
    });
    const rv = returned.calls.find((c) => c.key === 'verify_engineer:verify');
    check(returned.result.status !== 'needs_input' && rv && rv.ins.stress === false && !Object.keys(returned.result.task_def).some((k) => OLD.test(k)),
      `an old field the Intake returns is dropped with every field beyond the task's: ${returned.result.status}, ${JSON.stringify(returned.result.task_def)}`);
    // The script, the documents and the Intake's instructions name none of them.
    const src = readFileSync(SCRIPT, 'utf8');
    check(!/long_context|stability:|\.stability\b|'stability'/.test(src), 'inferpilot.js reads no field of the gates before G3');
  }],
  ['intake: a complete definition starts without it', async () => {
    const r = await run({ mode: 'issue', task: 'i' });
    check(!r.keys.includes('intake:define') && r.phases[0] === 'Setup', `phases ${r.phases}`);
    check(r.result.task_def.mode === 'issue' && r.result.task_def.task === 'i', `task_def ${JSON.stringify(r.result.task_def)}`);
  }],
  ['intake: a request in plain words becomes a definition and the task runs', async () => {
    const r = await run({ request: 'DeepSeek-V4.1 在 MI355X 上 decode 太慢，8k 输入 1k 输出 64 并发，目标提升 5%', framework_dir: '' }, {
      'intake:define': () => ({ status: 'ready', summary: 'perf task',
        task_def: { mode: 'perf', task: 'DeepSeek-V4.1 decode throughput on MI355X', goal: '+5% output tok/s at c64',
          framework_dir: '/tmp/sglang', model_path: '/models/dsv41', workload: { isl: 8192, osl: 1024, conc: 64 },
          server_script: '/s/server.sh', client_script: '/s/client.sh' },
        provenance: { mode: 'inferred', workload: 'inferred', gpu_ids: 'default' }, assumptions: ['Setup picks free GPUs'], questions: [] }),
    });
    check(r.result.status === 'ready_for_review' && r.phases[0] === 'Intake' && r.phases[1] === 'Setup', `${r.result.status}: ${r.phases}`);
    const setup = r.calls.find((c) => c.key === 'director:setup');
    check(setup && setup.ins.mode === 'perf' && setup.ins.goal === '+5% output tok/s at c64'
      && setup.ins.workload.conc === 64, `setup sees the definition: ${JSON.stringify(setup && setup.ins)}`);
    check(setup && setup.ins.assumptions.length === 1, 'assumptions reach the roles');
    const intakeCall = r.calls.find((c) => c.key === 'intake:define');
    check(intakeCall.prompt.includes('MODE=undecided') && intakeCall.prompt.includes('change nothing')
      && !intakeCall.prompt.includes('restore_owner'), 'the intake is told it has no run directory and changes nothing');
    check(setup.prompt.includes('MODE=perf') && setup.prompt.includes('restore_owner.sh'), 'later roles keep the ownership rule');
    check(r.result.task_def.mode === 'perf' && r.result.assumptions.length === 1, 'the run records the definition it used');
  }],
  ['intake: missing information comes back as questions, and answers continue the task', async () => {
    const intake = { 'intake:define': (ins) => (ins.answers && ins.answers.workload
      ? { status: 'ready', task_def: { mode: 'perf', task: 'p', framework_dir: '/tmp/sglang', model_path: '/models/m', workload: ins.answers.workload, server_script: '/s/server.sh', client_script: '/s/client.sh' }, questions: [] }
      : { status: 'needs_input', task_def: { mode: 'perf', task: 'p', framework_dir: '/tmp/sglang', model_path: '/models/m', server_script: '/s/server.sh', client_script: '/s/client.sh' },
        questions: [{ field: 'workload', question: 'Which workload?', why: 'fixed before profiling', default: '{"isl":8192}' }] }) };
    const first = await run({ request: 'make it faster' }, intake);
    const next = first.result.next || {};
    check(asks(first, 'workload') && (next.ask || []).some((q) => q.field === 'workload') && 'workload' in ((next.rerun_with || {}).answers || {}),
      `first: ${JSON.stringify(first.result.questions)} | next ${JSON.stringify(next)}`);
    check(first.result.run_dir === '' && !first.keys.includes('director:report'), 'nothing was created');
    const again = await run({ request: 'make it faster', answers: { workload: { isl: 8192, osl: 1024, conc: 64 } } }, intake);
    check(again.result.status === 'ready_for_review', `with the answer: ${again.result.status}`);
    const asText = await run({ request: 'make it faster', answers: '{"workload": {"isl": 8192, "osl": 1024, "conc": 64}}' }, intake);
    check(asText.result.status === 'ready_for_review', `answers as a JSON string: ${asText.result.status}`);
  }],
  ['intake: the code still checks a definition the intake calls ready', async () => {
    const r = await run({ request: 'speed up decode' }, {
      'intake:define': () => ({ status: 'ready', task_def: { mode: 'perf', task: 'p', framework_dir: '/tmp/sglang', model_path: '/models/m' }, questions: [] }),
    });
    check(asks(r, 'workload'), `a ready definition without a workload: ${r.result.status}`);
  }],
  ['intake: fields the caller set win over what the intake inferred', async () => {
    const r = await run({ request: 'look at 38849', mode: 'issue', task: 'https://github.com/sgl-project/sglang/issues/38849' }, {
      'intake:define': () => ({ status: 'ready', task_def: { mode: 'feature', task: 'something else', framework_dir: '/tmp/sglang', model_path: '/m' }, questions: [] }),
    });
    check(r.result.mode === 'issue' && r.result.task_def.task.endsWith('/38849'), `mode ${r.result.mode}, task ${r.result.task_def.task}`);
  }],
  ['intake: a gate the request asks for is kept beside a goal the caller gave', async () => {
    const r = await run({ request: 'port this PR and run the 48-hour workload stress test', mode: 'feature', task: 't', goal: '20% faster',
      client_script: '/s/client.sh' }, {
      'intake:define': () => ({ status: 'ready', questions: [],
        task_def: { mode: 'feature', task: 't', goal: 'the port passes its gates', stress: true } }),
    });
    check(r.result.status === 'ready_for_review', `status ${r.result.status}`);
    const ve = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(ve && ve.ins.goal === '20% faster' && ve.ins.stress === true,
      `the caller's goal, and the gate the request asked for: ${JSON.stringify(ve && [ve.ins.goal, ve.ins.stress])}`);
    check(r.result.task_def.goal === '20% faster' && r.result.task_def.stress === true, 'both are in the definition the run records');
    const off = await run({ request: 'port this PR and run the 48-hour workload stress test', mode: 'feature', task: 't', stress: false }, {
      'intake:define': () => ({ status: 'ready', questions: [], task_def: { mode: 'feature', task: 't', stress: true } }),
    });
    const ov = off.calls.find((c) => c.key === 'verify_engineer:verify');
    check(ov && ov.ins.stress === false, 'a field the caller set still wins over the intake');
  }],
  ['intake: a gate field the intake fills with another word than true or false is asked for again, never read as off', async () => {
    const answers = [];
    const r = await run({ request: 'port this PR and run the workload stress test', mode: 'feature', task: 't', client_script: '/s/client.sh' }, {
      'intake:define': (ins, n) => {
        answers.push(n === 1 ? 'yes' : true);
        return { status: 'ready', questions: [], task_def: { mode: 'feature', task: 't', stress: answers[answers.length - 1] } };
      },
    }, { schemaRetries: 1 });
    check(answers.length === 2 && answers[0] === 'yes', `"yes" does not match the schema, and the intake answers again: ${JSON.stringify(answers)}`);
    const ve = r.calls.find((c) => c.key === 'verify_engineer:verify');
    check(ve && ve.ins.stress === true, 'the gate the request asked for is on');
  }],
  ['intake: the caller\'s word on the gate reaches the Intake as true or false, and an answer that copies it passes the schema', async () => {
    // The Intake's schema takes the word as true or false and in no other form. " true " and "TRUE" are the word
    // too (stressWord): given to the Intake as written, an answer that copied the field would fail the schema as a
    // whole, and the reading of the request would be lost with it. So the Intake is given the word itself.
    const copies = (seen) => ({ 'intake:define': (ins) => {
      seen.push({ given: ins.given, answers: ins.answers });
      return { status: 'ready', questions: [], assumptions: ['read from the request'],
        task_def: { ...ins.answers, ...ins.given, mode: 'feature', task: 'the task the request names', client_script: '/s/client.sh', server_script: '/s/server.sh' } };
    } });
    for (const [written, want] of [[' true ', true], ['TRUE', true], ['\ttrue\n', true], [' False ', false], ['FALSE', false], ['true', true], [false, false]]) {
      for (const how of ['field', 'answer']) {
        const seen = [];
        const said = how === 'field' ? { stress: written } : { answers: { stress: written } };
        const r = await run({ request: 'port this PR', mode: 'feature', ...said }, copies(seen), { schemaRetries: 0 });
        const got = seen[0] && (how === 'field' ? seen[0].given.stress : seen[0].answers.stress);
        check(seen.length === 1 && got === want, `the Intake is given ${JSON.stringify(written)} (${how}) as ${want}: ${JSON.stringify(seen[0])}`);
        const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
        check(r.result.status !== 'needs_input' && r.result.task_def.task === 'the task the request names' && r.result.task_def.stress === want
          && v && v.ins.stress === want && (r.result.assumptions || []).includes('read from the request'),
          `its answer, which copies the field, passes the schema, and the reading of the request is kept (${JSON.stringify(written)}, ${how}): `
          + `${r.result.status}, ${JSON.stringify(r.result.task_def)}`);
      }
    }
    // A value that is no such word is not given to the Intake, which could only copy it into an answer the schema
    // refuses. The reading of the request is kept, and the run asks about the value itself, once.
    for (const [value, how] of [['yes', 'field'], [['true'], 'field'], [1, 'answer'], ['on', 'answer']]) {
      const seen = [];
      const said = how === 'field' ? { stress: value } : { answers: { stress: value } };
      const r = await run({ request: 'port this PR', mode: 'feature', ...said }, copies(seen), { schemaRetries: 0 });
      check(seen.length === 1 && !('stress' in seen[0].given) && !('stress' in seen[0].answers),
        `${JSON.stringify(value)} (${how}) is not handed to the Intake: ${JSON.stringify(seen[0])}`);
      check(r.result.status === 'needs_input' && eqList((r.result.questions || []).map((q) => q.field), ['stress'])
        && r.result.task_def.task === 'the task the request names',
        `and is asked about, with the reading of the request kept: ${r.result.status}, ${JSON.stringify(r.result.task_def)}`);
    }
    // Without a request the definition has the word itself as well, and so has what a rerun is handed.
    const plain = await run({ mode: 'issue', task: 't', stress: ' TRUE ', server_script: '/s/server.sh' });
    check(plain.result.task_def.stress === true, `the definition the run records has the word, not how it was written: ${JSON.stringify(plain.result.task_def.stress)}`);
    // The Intake's own word is kept as the word too.
    const reads = await run({ request: 'port this PR and run the workload stress test', mode: 'feature', task: 't' }, {
      'intake:define': () => ({ status: 'ready', questions: [], task_def: { mode: 'feature', task: 't', client_script: '/s/client.sh', server_script: '/s/server.sh', stress: 'true' } }) });
    check(reads.result.task_def.stress === true, `the Intake's "true" is recorded as true: ${JSON.stringify(reads.result.task_def.stress)}`);
  }],
  ['intake: stress is the user\'s to set or the Intake\'s to read from a request, a stress test or a long-context test, and what the Intake assumed is in the log before anything starts', async () => {
    // G3 is one test, and one field turns it on. The user sets it, or the Intake reads it from the words of the
    // request: a stress test (压测), a long-context test (长上下文测试), a stability or soak run all ask for it.
    const reads = (stress, assumptions) => ({ 'intake:define': (ins) => ({ status: 'ready', questions: [], ...(assumptions ? { assumptions } : {}),
      task_def: { ...ins.given, mode: ins.given.mode || 'feature', task: 't', client_script: '/s/client.sh', server_script: '/s/server.sh', ...(stress === undefined ? {} : { stress }) } }) });
    const at = (r, re) => r.lines.findIndex((l) => re.test(l));
    const SETUP = /^=== PHASE.*: Setup ===/;
    const assumed = (r) => r.lines.filter((l) => l.startsWith('[inferpilot] the Intake assumes: ')).map((l) => l.slice('[inferpilot] the Intake assumes: '.length));
    const reported = (r) => (r.calls.find((c) => c.key === 'director:report') || { ins: {} }).ins.assumptions;
    for (const request of ['把这个 PR 移植过来，并做压测', '移植这个 PR，再跑一下长上下文测试', 'port this PR and run a long-context test', 'port this PR and soak it']) {
      const words = `stress is on: read from the request ("${request}")`;
      const r = await run({ request, mode: 'feature' }, reads(true, [words]));
      const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
      check(r.result.status === 'ready_for_review' && v && v.ins.stress === true && r.result.task_def.stress === true,
        `"${request}": the Intake's reading turns G3 on: ${r.result.status}, stress ${v && v.ins.stress}`);
      // A load of more than two days is in the log, with the words it was read from, before anything starts.
      check(eqList(assumed(r), [words]) && at(r, SETUP) > r.lines.indexOf(`[inferpilot] the Intake assumes: ${words}`)
        && eqList(r.result.assumptions, [words]) && eqList(reported(r), [words]),
        `"${request}": what the Intake assumed is in the log before Setup, and in the result and the report: ${JSON.stringify(assumed(r))}`);
    }
    // The caller's own word decides, whatever the Intake reads: as a field, or as an answer.
    for (const [said, want] of [[{ stress: false }, false], [{ answers: { stress: 'false' } }, false], [{ stress: true }, true], [{ answers: { stress: ' TRUE ' } }, true]]) {
      const r = await run({ request: 'port this PR and run a long-context test', mode: 'feature', ...said }, reads(!want));
      const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
      check(r.result.status !== 'needs_input' && v && v.ins.stress === want && r.result.task_def.stress === want,
        `the caller's ${JSON.stringify(said)} decides, whatever the Intake returns: ${r.result.status}, stress ${v && v.ins.stress}`);
    }
    // Nor does the Intake ask against that word. A question of its own on the gate, put again by every rerun that
    // reads the same request, would keep the run at its questions for good: with the caller's word, true or false,
    // it is not put. Without that word it is, and so is the question about a value that is no word; the Intake's
    // other questions stand either way.
    const asksOf = (r) => (r.result.questions || []).map((q) => q.field);
    const asksAgain = (more) => ({ 'intake:define': (ins) => ({ status: 'needs_input',
      questions: [{ field: 'stress', question: 'Should the run include G3?', why: 'the request may ask for a stress test', options: ['true', 'false'] }, ...(more || [])],
      task_def: { ...ins.given, mode: 'feature', task: 't', client_script: '/s/client.sh', server_script: '/s/server.sh' } }) });
    const unsure = { request: 'port this PR, and stress it if that is cheap', mode: 'feature' };
    const first = await run(unsure, asksAgain());
    check(first.result.status === 'needs_input' && eqList(asksOf(first), ['stress']), `the Intake's question on the gate is put while the caller has said nothing: ${asksOf(first)}`);
    for (const [word, want] of [[true, true], ['true', true], [' TRUE ', true], [false, false], ['false', false]]) {
      for (const said of [{ stress: word }, { answers: { stress: word } }]) {
        const r = await run({ ...unsure, ...said }, asksAgain());
        const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
        check(r.result.status !== 'needs_input' && v && v.ins.stress === want,
          `the Intake's question is not put against the caller's ${JSON.stringify(said)}: ${r.result.status} ${asksOf(r)}, stress ${v && v.ins.stress}`);
      }
    }
    for (const said of [{ stress: 'yes' }, { answers: { stress: ['true'] } }]) {
      const r = await run({ ...unsure, ...said }, asksAgain());
      check(r.result.status === 'needs_input' && eqList(asksOf(r), ['stress']), `a value that is no word is still asked about, once: ${JSON.stringify(said)} ${asksOf(r)}`);
    }
    const twoGaps = await run({ ...unsure, stress: true }, asksAgain([{ field: 'model_path', question: 'Which model?', why: 'w' }]));
    check(eqList(asksOf(twoGaps), ['model_path']), `the Intake's other questions stand: ${asksOf(twoGaps)}`);
    // Without a request the Intake has no words to read the gate from: what it returns of it is on nobody's word,
    // and is not taken. (The Intake runs here because the definition is not complete without it.) The caller's own
    // field turns the gate on there as anywhere.
    for (const value of [true, 'true']) {
      const r = await run({ mode: 'issue', task: 't', client_script: '' }, reads(value));
      const v = r.calls.find((c) => c.key === 'verify_engineer:verify');
      check(r.keys.includes('intake:define') && r.result.status !== 'needs_input' && v && v.ins.stress === false && !('stress' in r.result.task_def),
        `without a request, the Intake's stress ${JSON.stringify(value)} turns nothing on: ${r.result.status}, stress ${v && v.ins.stress}`);
    }
    const own = await run({ mode: 'issue', task: 't', client_script: '', stress: true }, reads(undefined));
    const ov = own.calls.find((c) => c.key === 'verify_engineer:verify');
    check(own.keys.includes('intake:define') && ov && ov.ins.stress === true, `and the caller's own field does: ${own.result.status}, stress ${ov && ov.ins.stress}`);
    // The list has each line once: an assumption given twice, or with blanks around it, is one line, and a blank none.
    const listed = ['Setup picks free GPUs', 'framework=sglang (default)'];
    const twice = await run({ request: 'port this PR', mode: 'feature' },
      reads(undefined, ['Setup picks free GPUs', ' Setup picks free GPUs ', '', 'framework=sglang (default)', 'Setup picks free GPUs']));
    check(eqList(twice.result.assumptions, listed) && eqList(assumed(twice), listed) && eqList(reported(twice), listed),
      `the log, the result and the report have one list, each line once: ${JSON.stringify(assumed(twice))}`);
    // A run that stops at its questions has said the list too, and its record holds it.
    const stops = await run({ request: 'port this PR', mode: 'feature' }, { 'intake:define': (ins) => ({ status: 'needs_input', assumptions: ['Setup picks free GPUs'],
      questions: [{ field: 'model_path', question: 'Which model?', why: 'w' }],
      task_def: { ...ins.given, mode: 'feature', task: 't', client_script: '/s/client.sh', server_script: '/s/server.sh', model_path: '' } }) });
    check(stops.result.status === 'needs_input' && eqList(stops.result.assumptions, ['Setup picks free GPUs']) && eqList(assumed(stops), ['Setup picks free GPUs']),
      `a run that stops at its questions has the list in its log and its record: ${JSON.stringify(stops.result.assumptions)}`);
    // A definition that starts without the Intake has no such line.
    const direct = await run({ mode: 'feature', task: 't', stress: true });
    check(!direct.keys.includes('intake:define') && !assumed(direct).length && !(direct.result.assumptions || []).length,
      `a definition that needs no Intake has no assumption of the Intake's: ${JSON.stringify(direct.result.assumptions)}`);
    const doc = readFileSync(path.join(INFERPILOT, 'roles', 'intake.md'), 'utf8').replace(/\s+/g, ' ');
    check(doc.includes('a stress test (压测, workload 压测), a long-context test (长上下文测试), a stability or soak run')
      && doc.includes('Where you read it from the request, say in `assumptions` which words you read it from')
      && doc.includes('A `stress` the caller gave, as a field or as an answer, is the definition\'s: leave it as it is, and ask nothing about it')
      && doc.includes('Without a request there is nothing to read it from: leave it out, since what you return of it then is not taken'),
      'the Intake is told which words ask for the gate, to say which it read, and whose word stands');
  }],
  ['intake: a run with stress on says before anything starts that G3 is on and whose word turned it on, and its result and its report have it', async () => {
    // G3 keeps the machine for more than two days. A run that has it on says so in its log before anything starts,
    // by itself, with whose word turned it on: the field set in the call, an answer, or what the Intake read from
    // the words of a request. The last is a model's reading, and the line says how the task runs without the gate.
    // The result records the same (provenance.stress, the run's own word and not the Intake's), and the report is
    // given it (stress_from), alone of the roles. Until now only the Intake's assumptions said it, where the
    // Intake wrote one.
    const G3 = 'Verify runs G3, the workload stress test, the client kept up for more than 48 hours against one server';
    const LINES = {
      given: `[inferpilot] stress is on, set in the call: ${G3}`,
      user: `[inferpilot] stress is on, set by an answer: ${G3}`,
      inferred: `[inferpilot] stress is on, read by the Intake from the request, a model's reading and not the user's word: ${G3}. `
        + 'stress=false, in the call or as an answer, runs the task without it',
    };
    const said = (r) => r.lines.filter((l) => /stress is on/.test(l));
    const at = (r, re) => r.lines.findIndex((l) => re.test(l));
    const report = (r) => (r.calls.find((c) => c.key === 'director:report') || { ins: {} }).ins;
    // The line is there once, after the route and before the route's first phase. The result has the word, and
    // the report is given it; no other role is, since none has anything to do with whose word it was.
    const says = (r, from) => eqList(said(r), [LINES[from]]) && at(r, /^\[inferpilot\] Route: /) >= 0
      && at(r, /^\[inferpilot\] Route: /) < r.lines.indexOf(LINES[from]) && r.lines.indexOf(LINES[from]) < at(r, /^=== PHASE.*: Setup ===/)
      && r.result.task_def.stress === true && r.result.provenance.stress === from && report(r).stress_from === from
      && r.calls.every((c) => c.key === 'director:report' || !('stress_from' in c.ins));
    const silent = (r) => !said(r).length && !r.calls.some((c) => 'stress_from' in c.ins);
    const shown = (r) => `${JSON.stringify(said(r))}, provenance ${JSON.stringify(r.result.provenance)}, report ${JSON.stringify(report(r).stress_from)}`;
    const FEATURE = { mode: 'feature', task: 't' };
    const SOAK = { request: '移植这个 PR，并做压测', mode: 'feature' };
    const reads = (task_def, more) => ({ 'intake:define': (ins) => ({ status: 'ready', questions: [], ...(more || {}),
      task_def: { ...ins.given, mode: 'feature', task: 't', client_script: '/s/client.sh', server_script: '/s/server.sh', ...(task_def || {}) } }) });

    // The field, and an answer: the caller's own word, as it is read wherever it is read (" TRUE " is the word).
    for (const word of [true, 'true', ' TRUE ']) {
      const field = await run({ ...FEATURE, stress: word });
      check(!field.keys.includes('intake:define') && says(field, 'given'), `the field ${JSON.stringify(word)}, without the Intake: ${shown(field)}`);
      const answer = await run({ ...FEATURE, answers: { stress: word } });
      check(!answer.keys.includes('intake:define') && says(answer, 'user'), `an answer ${JSON.stringify(word)}, without the Intake: ${shown(answer)}`);
    }
    // What the Intake read from the request: said as a model's reading, with how to run without the gate. The run
    // says it whether the Intake wrote an assumption for it or not, and whatever the Intake's own account says.
    const noWord = await run(SOAK, reads({ stress: true }));
    check(noWord.keys.includes('intake:define') && says(noWord, 'inferred') && !(noWord.result.assumptions || []).length,
      `the Intake's reading, with no assumption of its own for it: ${shown(noWord)}`);
    for (const claim of ['given', 'user', 'default', 'inferred']) {
      const r = await run(SOAK, reads({ stress: true }, { provenance: { stress: claim, mode: 'given', gpu_ids: 'default' }, assumptions: ['Setup picks free GPUs'] }));
      check(says(r, 'inferred') && JSON.stringify(r.result.provenance) === JSON.stringify({ mode: 'given', gpu_ids: 'default', stress: 'inferred' }),
        `the Intake's account says stress is "${claim}", and the run's own word stands; the rest of the account is kept: ${shown(r)}`);
      const assumedAt = r.lines.indexOf('[inferpilot] the Intake assumes: Setup picks free GPUs');
      check(assumedAt >= 0 && assumedAt < r.lines.indexOf(LINES.inferred),
        `the line comes after what the Intake assumed, which is in the log: line ${assumedAt}, then line ${r.lines.indexOf(LINES.inferred)}`);
    }
    // With a request, the caller's word is still the caller's: the field over an answer, an answer over the Intake's reading.
    for (const [args, intake, from] of [
      [{ ...SOAK, stress: true }, reads({ stress: true }), 'given'], [{ ...SOAK, stress: true }, reads(), 'given'],
      [{ ...SOAK, stress: ' true ', answers: { stress: false } }, reads({ stress: false }), 'given'],
      [{ ...SOAK, answers: { stress: 'TRUE' } }, reads({ stress: true }), 'user'], [{ ...SOAK, answers: { stress: true } }, reads(), 'user']]) {
      const r = await run(args, intake);
      check(says(r, from), `${JSON.stringify(args)} is on by "${from}": ${shown(r)}`);
    }
    // A gate that is off says nothing, and the report is given nothing of it. The record still says whose word the
    // definition's stress is, and has none for a definition without one, whatever the Intake's account claims.
    for (const [args, intake, from] of [
      [{ ...SOAK, stress: false }, reads({ stress: true }, { provenance: { stress: 'inferred' } }), 'given'],
      [{ ...SOAK, answers: { stress: 'false' } }, reads({ stress: true }), 'user'],
      [{ ...SOAK, stress: false, answers: { stress: true } }, reads({ stress: true }), 'given'],
      [SOAK, reads({ stress: false }), 'inferred'],
      [SOAK, reads(undefined, { provenance: { stress: 'inferred' } }), undefined], [{ ...FEATURE }, undefined, undefined],
      // without a request the Intake has no words to read the gate from, and what it returns of it is not taken
      [{ mode: 'issue', task: 't', client_script: '' }, reads({ mode: 'issue', stress: true }, { provenance: { stress: 'inferred' } }), undefined]]) {
      const r = await run(args, intake);
      check(r.result.status !== 'needs_input' && silent(r) && r.result.task_def.stress !== true && r.result.provenance.stress === from,
        `${JSON.stringify(args)} is off, says nothing, and its record has "${from}": ${r.result.status}, ${shown(r)}`);
    }
    // Every mode that has a Verify says it. A scan runs none, and says nothing of a stress it was given.
    for (const mode of ['issue', 'ci', 'perf']) {
      const r = await run({ mode, task: 't', stress: true, server_script: '/s/server.sh' });
      check(says(r, 'given'), `${mode}: ${shown(r)}`);
    }
    const scan = await run({ mode: 'scan', stress: true });
    check(scan.result.status === 'queued' && silent(scan) && scan.result.provenance.stress === 'given', `a scan says nothing of it: ${shown(scan)}`);
    // The line is the run's, not the Intake's: an Intake that returned nothing leaves it as it is.
    const failed = await run({ ...SOAK, task: 't', stress: true }, { 'intake:define': () => ({ status: 'maybe' }) });
    check(says(failed, 'given') && failed.result.phases[0].summary.includes('returned nothing'), `with an Intake that returned nothing: ${shown(failed)}`);
    // A stop named before Verify does not take the line away: the control file can lift it while the run goes on.
    const early = await run({ ...FEATURE, stress: true, stop_after: 'Spec' });
    check(early.result.status === 'stopped' && eqList(said(early), [LINES.given]) && early.result.provenance.stress === 'given'
      && report(early).stress_from === 'given', `a run that stops after Spec: ${early.result.status}, ${shown(early)}`);
    // A run that stops at the Intake has started nothing, and says nothing of the gate; its record has the word.
    const asking = await run(SOAK, { 'intake:define': (ins) => ({ status: 'needs_input', questions: [{ field: 'model_path', question: 'Which model?', why: 'w' }],
      provenance: { stress: 'given' },
      task_def: { ...ins.given, mode: 'feature', task: 't', client_script: '/s/client.sh', server_script: '/s/server.sh', model_path: '', stress: true } }) });
    check(asking.result.status === 'needs_input' && !said(asking).length && asking.result.task_def.stress === true
      && asking.result.provenance.stress === 'inferred', `a run that stops at its questions: ${asking.result.status}, ${shown(asking)}`);
    const refused = await run({ ...SOAK, stress: true }, { 'intake:define': () => ({ status: 'rejected', task_def: {}, questions: [], reason: 'not InferPilot\'s' }) });
    check(refused.result.status === 'rejected' && !said(refused).length && refused.result.provenance.stress === 'given',
      `a request that is rejected: ${refused.result.status}, ${shown(refused)}`);
    // A value that is no word turns nothing on and is asked about: no line, and the record says whose value it is.
    const noSuchWord = await run({ ...FEATURE, stress: 'yes' });
    check(noSuchWord.result.status === 'needs_input' && !said(noSuchWord).length && noSuchWord.result.provenance.stress === 'given',
      `a value that is neither true nor false: ${noSuchWord.result.status}, ${shown(noSuchWord)}`);
  }],
  ['intake: a request outside InferPilot is rejected with what to do instead', async () => {
    const r = await run({ request: 'push my branch and comment on the PR' }, {
      'intake:define': () => ({ status: 'rejected', task_def: {}, questions: [], reason: 'InferPilot never pushes or posts; run the push yourself' }),
    });
    check(r.result.status === 'rejected' && r.result.reason.includes('never pushes'), `status ${r.result.status}`);
    check(!r.keys.includes('director:setup'), 'nothing started');
  }],
  ['intake: an intake that returns nothing falls back to the given fields', async () => {
    const r = await run({ request: 'this issue', mode: 'issue', task: 'i' }, { 'intake:define': () => ({ status: 'maybe' }) });
    check(r.result.status === 'ready_for_review' && r.result.phases[0].summary.includes('returned nothing'), `status ${r.result.status}`);
  }],
  ['roles: every field an answer must have is named where its role documents the PHASE', async () => {
    const src = readFileSync(SCRIPT, 'utf8');
    const sites = new Set([...src.matchAll(CALL_SITE)].map((m) => `${m[1]}:${m[2]}`));
    if (!ONLY) for (const key of sites) check(CONTRACTS.has(key), `no scenario sends ${key} a prompt`);
    for (const [key, required] of CONTRACTS) {
      const [role, ph] = key.split(':');
      const section = phaseSection(readFileSync(path.join(INFERPILOT, 'roles', `${role}.md`), 'utf8'), ph);
      for (const field of required) {
        // As a key or in code ("culprit", `culprit`), not a word of the prose around it.
        check(new RegExp(`["\`]${field}["\`]`).test(section), `roles/${role}.md PHASE=${ph} does not name ${field}, which the answer must have`);
      }
    }
  }],
  ['phases: every phase a run entered is in meta.phases, which Claude Code shows; in a whole dry run, every listed one is entered', async () => {
    const src = readFileSync(SCRIPT, 'utf8');
    const meta = src.slice(0, src.indexOf('\n};') + 3);
    const listed = [...meta.matchAll(/\{ title: '([^']+)', detail:/g)].map((m) => m[1]);
    check(listed.length >= 15 && ENTERED.size > 0, `found ${listed.length} listed, ${ENTERED.size} entered`);
    for (const p of ENTERED) check(listed.includes(p), `a run entered ${p}, which meta.phases does not list`);
    if (!ONLY) for (const p of listed) check(ENTERED.has(p), `meta.phases lists ${p}, which no scenario enters`);
  }],
  ['groups: the runner of every mode a task group\'s scenarios ran is one of its entry points (tests/groups.json)', async () => {
    const groups = JSON.parse(readFileSync(path.join(INFERPILOT, 'tests', 'groups.json'), 'utf8'));
    const table = /^const RUNNERS = \{([^}]*)\}/m.exec(readFileSync(SCRIPT, 'utf8'));
    const runners = Object.fromEntries([...(table ? table[1] : '').matchAll(/(\w+): (\w+)/g)].map((m) => [m[1], m[2]]));
    check(Object.keys(runners).length >= 5, `found the runners ${JSON.stringify(runners)}`);
    for (const [g, spec] of Object.entries(groups)) {
      for (const prefix of g === 'basic' ? [] : spec.dry_run) {
        for (const mode of MODES_RUN.get(prefix) || []) {
          check(spec.code.includes(runners[mode]), `${prefix}: its scenarios ran ${mode}; add ${runners[mode]} to ${g}'s code`);
        }
      }
    }
  }],
  ['next: every result says what comes after it, asks and offers what fits how it ended, and both sessions\' instructions act on it', async () => {
    const seen = new Set();
    for (const { scenario, result: r } of RESULTS) {
      const n = r.next || {};
      const again = n.rerun_with;
      const where = `${scenario.split(':')[0]}, ${r.status}`;
      seen.add(r.status);
      check(typeof n.say === 'string' && n.say.length > 10, `${where}: next.say ${JSON.stringify(n.say)}`);
      if (r.status === 'needs_input') {
        check((n.ask || []).length > 0 && n.ask.every((q) => q.field in ((again || {}).answers || {})),
          `${where}: asks ${JSON.stringify(n.ask)}, runs again with ${JSON.stringify(again)}`);
      } else if (r.status === 'awaiting_design_review' || (r.status === 'stopped' && r.stopped_at === 'Design' && r.mode === 'feature')) {
        check(again && again.resume_from === 'implement' && again.run_dir === r.run_dir, `${where}: runs again with ${JSON.stringify(again)}`);
      } else if (r.status === 'blocked' && r.stopped_at === 'Verify' && ['feature', 'perf'].includes(r.mode)
        && r.phases.some((p) => p.phase === 'Verify' && p.summary === 'the verify engineer returned nothing')) {
        // Unless a call of the run timed out and the run had no runner to tag its processes: the result says that
        // no run from Verify is offered, and offers none.
        const unseen = (r.attention || []).some((a) => /^timed out after /.test(a.issue)) && n.say.includes('is not offered again from Verify');
        check(unseen ? again === undefined
          : again && again.resume_from === 'verify' && again.run_dir === r.run_dir && ['', 'Verify', 'Performance', 'Review'].includes(again.stop_after)
            && again.mode === r.mode && again.task === r.task_def.task,
          `${where}: a Verify without a result runs again from Verify on the task the run validated, with no stop that is behind it: ${JSON.stringify(again)}`);
      } else if (r.status === 'stopped' && r.task_def.resume_from === 'verify' && r.stopped_at !== 'Setup') {
        check(again && again.stop_after === '' && again.resume_from === '' && again.run_dir === '' && again.request === ''
          && again.mode === r.mode && again.task === r.task_def.task,
          `${where}: a run resumed from Verify that stopped at Verify or after it runs again from its start: ${JSON.stringify(again)}`);
      } else if (r.status === 'stopped') {
        check(again && again.stop_after === '', `${where}: runs again with ${JSON.stringify(again)}`);
      } else if (r.status === 'busy') {
        check(again && Object.keys(again).length === 0, `${where}: runs again as it was: ${JSON.stringify(again)}`);
      } else {
        check(again === undefined, `${where}: nothing to run again, yet ${JSON.stringify(again)}`);
      }
      if (r.status === 'queued') {
        check((n.start || []).length > 0 && n.start.every((s) => s.args.mode && s.args.inferpilot_dir === INFERPILOT), `${where}: starts ${JSON.stringify(n.start)}`);
      }
      // A run that verified someone else's pull request has a comment to post, and nothing of its own to push.
      if (r.status === 'ready_for_review' && r.pr && r.pr.comment_for) {
        check((n.user || []).some((u) => /^post the verification comment on /.test(u)), `${where}: the comment is the user's to post: ${JSON.stringify(n.user)}`);
      } else if (r.status === 'ready_for_review') {
        check((n.user || []).some((u) => /\bpush\b/.test(u)), `${where}: the push is the user's: ${JSON.stringify(n.user)}`);
      }
    }
    if (!ONLY) {
      for (const s of ['needs_input', 'rejected', 'awaiting_design_review', 'stopped', 'busy', 'blocked', 'queued', 'ready_for_review',
        'handed_off', 'triaged', 'fixed_on_main', 'not_reproduced', 'no_gain', 'dropped']) check(seen.has(s), `no scenario ends ${s}`);
    }
    const src = readFileSync(SCRIPT, 'utf8');
    const whenToUse = (/whenToUse: '((?:[^'\\]|\\.)*)'/.exec(src) || [, ''])[1];
    const agents = readFileSync(path.join(INFERPILOT, 'AGENTS.md'), 'utf8');
    for (const k of new Set(RESULTS.flatMap(({ result }) => Object.keys(result.next || {})))) {
      check(whenToUse.includes(`next.${k}`), `inferpilot.js's whenToUse does not tell Claude Code what to do with next.${k}`);
      check(agents.includes(`next.${k}`), `AGENTS.md does not tell a Cursor agent what to do with next.${k}`);
    }
  }],
];

const PREFIXES = new Set(scenarios.map(([name]) => name.split(':')[0]));
if (ONLY && (!ONLY.size || [...ONLY].some((p) => !PREFIXES.has(p)))) {
  console.error(`--only: no scenarios named ${[...ONLY].filter((p) => !PREFIXES.has(p)).join(', ') || '(none given)'}; `
    + `the names begin ${[...PREFIXES].join(', ')}`);
  process.exit(2);
}
for (const [name, fn] of scenarios) {
  if (ONLY && !ONLY.has(name.split(':')[0])) continue;
  const before = failed;
  SCENARIO = name;
  try {
    await fn();
  } catch (e) {
    failed++;
    console.error(`  FAIL: threw ${e && e.stack ? e.stack : e}`);
  }
  console.log(`${failed === before ? 'ok  ' : 'FAIL'} ${name}`);
}
console.log(`\n${passed} checks passed, ${failed} failed.`);
process.exit(failed ? 1 : 0);
