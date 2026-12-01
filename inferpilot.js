export const meta = {
  name: 'inferpilot',
  description: 'InferPilot: the framework agent for open-source LLM inference frameworks on AMD GPUs (sglang first). It turns one task (an upstream feature to bring to AMD, an AMD user issue, a red AMD CI job, a system-level performance gap) into a verified, reviewable pull request: correct first (independent unit gates, G0 and G2 against a same-pattern baseline, G3, the workload stress test, when the task asks, an investigation loop with controls), then fast (equal-budget G5), within the community rules of knowledge/guardrails.md. mode=scan writes the day\'s report on the framework (the AMD CI on main, user issues by priority, upstream changes AMD needs to follow, and the model support dashboard: which sglang features each roadmap model supports on NVIDIA and on AMD, and what changed in it since the previous report) and ranks the tasks in it, changing no code. InferPilot never pushes and never posts upstream: it prepares the branch, the PR body and the reply drafts for a human; what it posts goes to its own repository, only with the user\'s GITHUB_TOKEN: the knowledge a run proved, as a pull request for a human to merge, and a scan\'s daily report, as an issue (when the token cannot write there, a local file for a human to share).',
  whenToUse: 'Pass args.inferpilot_dir (absolute path of the InferPilot checkout, required) and the task, either as args.request (the user\'s words, any language; the Intake phase turns it into a task definition) or as the task-definition fields of templates/task_definition.md: args.mode (feature | issue | ci | perf | scan), args.task (the upstream PR or design, issue URL, CI job or tracker cluster, or performance goal), args.framework_dir (the framework checkout; for sglang the image\'s /sgl-workspace/sglang by default), args.model_path (required for feature and perf, and for an issue or a ci task that can reach a fix: a fix that changes code the server runs is measured against the base, G2 on gsm8k and G5 on args.client_script; with stop_after at a phase before the fix it needs neither), args.workload (required for perf: the fixed benchmark every measurement uses), args.server_script (required for feature and perf: a script that starts the baseline server; InferPilot sets PORT, HIP_VISIBLE_DEVICES and PYTHONPATH, and EXTRA_ARGS carries the feature flags; or "template", InferPilot\'s templates/harness/server.sh after the model\'s sglang cookbook recipe, only when the user takes it) and args.client_script (required for feature and perf, where G5 measures every change, and for an issue or a ci task that can reach a fix: runs the workload against PORT and writes to OUT_DIR; or "template", InferPilot\'s templates/harness/perf.sh on the task\'s workload, only when the user takes it and gives the whole workload; on it a feature is judged only to be no slower than the baseline, never on its source\'s gain), args.accuracy_script (optional: the user\'s own, run against API_URL with TAG and RESULT_ROOT; without one InferPilot\'s templates/harness/accuracy.sh runs scripts/eval_accuracy.sh), args.harness (values for the templates Setup renders with scripts/harness.py, e.g. {"CONTEXT_LENGTH": 8192}: each parameter takes the task\'s value, else the one the tests of the feature\'s source use, else, for the server, the model\'s sglang cookbook recipe, else the template\'s default), args.goal (what done means), args.framework (default sglang), args.platform, args.gpu_ids, args.container, args.apply_prs (perf: candidate PRs to apply; issue, ci: the open fix PR the run may verify, or none, since a pull request runs its author\'s code on this machine), args.sources, args.since, args.upstream_repos and args.rescan (scan: a report from the last 24 hours makes the run ask before scanning again), args.image (the image a task must run on; by default the newest daily one, and another stops Setup to ask) and args.image_ok, args.bisect_fixed (issue: when the reporter\'s code fails and main does not, find the commit that fixed it), args.confirm_leads (default false: leads, the problems roles met that are not the task\'s, are listed with how to reproduce them; true checks each on the base commit before the report and drafts an issue for those that show there), args.stop_after (a phase title), args.resume_from="implement" with args.run_dir (feature: continue after a human approved design.md), or "verify" with args.run_dir (feature, perf: Verify and what follows again, on the commit Implement verified, in a run whose Verify ended without a result), args.auto_approve_design (feature, default true: a design the architect flags, or L3 work, goes on to Implement and the report says no human approved it; false makes it wait at Design for a human; stop_after still stops), args.held_out, args.guards and args.sweep (performance checks beyond the workload and goal of the task, each off by default: a held-out operating point the gain must also hold at, guard workloads InferPilot picks, and points beyond those of the workload), args.tune (feature, default false: the feature runs at the configuration of the target PR or design; true lets a work package choose its knobs by measurement), args.stress (G3, the workload stress test, a correctness gate that runs only when the task asks, off by default: one long-context stress test, args.client_script on long prompts run back to back for more than 48 hours against one server, once in a run, which needs a server_script and a client_script; a request that asks for a stress test or for a long-context test asks for it, and the Intake sets it from those words), args.output_script (issue, ci: the user\'s own test that compares the outputs of a model that answers no text questions, a diffusion, speech or embedding model: the fix\'s with a baseline\'s, which is the base, or the last commit that served the configuration where the base cannot or where its outputs are the failure being fixed; where the run knows no such commit, the fix\'s outputs are kept and reported, not judged; G2 runs it in gsm8k\'s place, and a task that can reach a fix on such a model without one is asked for it after Setup, since InferPilot has no template for it), args.text_model (issue, ci: true or false, the user\'s word on whether the model answers text questions, where Setup took it for the wrong kind; with true G2 runs gsm8k on it and no output_script is asked for), args.kernel_backend (none | geak | command) with args.kernel_backend_dir (geak: the GEAK checkout, whose kernel lane runs as an outside program) or args.kernel_backend_command (command; for geak it replaces the default command), args.kernel_budget ({budget} in the command). A definition that lacks something its mode needs returns status=needs_input and starts nothing. Every result ends with next, what comes after the run: tell the user next.say; put each question of next.ask to the user, never answering one yourself, then run inferpilot.js again with the same args plus next.rerun_with, its answers filled in from the user\'s (they merge with the answers already given); offer each of next.start (a scan\'s top tasks) as a new run with its args, and start the one the user picks; next.user is what only the user does (the push, a reply to post, a daily report the director could not share). Operator settings: args.exp_root, args.review_model (the reviewer\'s model, where the runtime takes one per call), args.max_fix_rounds, args.max_investigate_rounds, args.max_review_rounds, args.max_work_packages, args.agent_retries, args.agent_timeout_ms.',
  phases: [
    { title: 'Intake', detail: 'intake: turn a request, or a definition with gaps, into a complete task definition; questions when something is missing' },
    { title: 'Setup', detail: 'director: run dir, the task\'s branch in the framework checkout, the server and client scripts, baseline (not in scan)' },
    { title: 'Spec', detail: 'director: feature_spec.md with measurable acceptance criteria [feature]' },
    { title: 'Recon', detail: 'analyst: code map and assumption table, gap type and level [feature]' },
    { title: 'Design', detail: 'architect: work packages, invariants, memory budget, startup rejections [feature]' },
    { title: 'Triage', detail: 'issue_triager: state checks, P0/P1/P2, action, reply draft [issue]' },
    { title: 'Reproduce', detail: 'issue_triager: reproduce on the reporter configuration [issue]' },
    { title: 'Diagnose', detail: 'investigator: root cause and fix work packages [issue]' },
    { title: 'Classify', detail: 'ci_guardian: code regression / dependency bump / test bug / flaky / infrastructure [ci]' },
    { title: 'Bisect', detail: 'ci_guardian: culprit commit, confirmation, fix work packages [ci]; the commit that fixed it, when the reporter\'s code fails and main does not [issue, bisect_fixed]' },
    { title: 'Profile', detail: 'perf_engineer: trace metrics and the opportunity list [perf]' },
    { title: 'Plan', detail: 'architect: performance work packages, kernel hand-offs, PRs to apply [perf]' },
    { title: 'Implement', detail: 'implementer per work package, independent test_engineer unit + feature-off gate, rollback on a measured failure' },
    { title: 'Kernel', detail: 'kernel_liaison: kernel hand-offs to args.kernel_backend (none records them; geak runs the kernel lane of a GEAK checkout as an outside program; command runs a kernel agent CLI); gains integrated as work packages' },
    { title: 'Verify', detail: 'verify_engineer: G0 and G2 against the same-pattern baseline, G3 (the workload stress test) when the task asks, plus mode gates; investigator loop on failure' },
    { title: 'Investigate', detail: 'investigator: controls first, hypothesis ledger, fix or baseline bug' },
    { title: 'Performance', detail: 'perf_engineer: G5 equal-budget A/B and guard workloads' },
    { title: 'Review', detail: 'reviewer: independent review of the diff and its evidence; requested changes come back as work packages' },
    { title: 'PR', detail: 'pr_engineer: hygiene, lint, upstream sync, pr_body.md, exact push command; never pushes' },
    { title: 'Collect', detail: 'scout: the AMD CI on main, user issues, upstream changes (platform gates, host syncs on request) -> candidates; the model support dashboard brought up to date; asks first when a report from the last 24 hours exists [scan]' },
    { title: 'Dispatch', detail: 'dispatcher: type, level, priority, dependencies, effort, ranking -> the daily report, with the model support dashboard and the cells of it that changed [scan]' },
    { title: 'Spinoff', detail: 'issue_triager: for each problem the run found that is not its own (a failure the baseline shares, or a lead a role reported), the upstream issue that tracks it or an issue draft for a human to file, and the definition that starts it; leads are listed, and checked on the base commit only with confirm_leads [when there are any]' },
    { title: 'Reply', detail: 'issue_triager: the reply draft rewritten from how the run ended; the Triage draft is kept beside it; reviewer: the draft checked against the run, what it finds rewritten once [issue]' },
    { title: 'Report', detail: 'director: final report for every outcome of a run that has its run directory (for a scan, the daily report, shared as an issue in InferPilot\'s own repository, else by a human), then frees the machine; curator: knowledge updates, proposed as a pull request to InferPilot\'s own repository' },
  ],
};

// ---------------------------------------------------------------------------
// Arguments. Control flow (phase order, retries, gates, budgets) lives here;
// agents are called only for judgement and for the work itself, and every agent
// returns structured JSON whose gate fields this script reads.
// ---------------------------------------------------------------------------
const RAW = args || {};
const MODES = ['feature', 'issue', 'ci', 'perf', 'scan'];
// The phases a run of each mode passes when nothing stops it early, logged as its route so that the log
// shows how far a run is (runtime/run.mjs numbers its phases from it). Intake, an issue's Bisect, Kernel,
// Investigate and Spinoff come on top when needed; a fix that changes no code the server runs logs its route
// again, without Performance.
const ROUTES = {
  feature: ['Setup', 'Spec', 'Recon', 'Design', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report'],
  issue: ['Setup', 'Triage', 'Reproduce', 'Diagnose', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Reply', 'Report'],
  ci: ['Setup', 'Classify', 'Bisect', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report'],
  perf: ['Setup', 'Profile', 'Plan', 'Implement', 'Verify', 'Performance', 'Review', 'PR', 'Report'],
  scan: ['Collect', 'Dispatch', 'Report'],
};
const logRoute = (route) => log(`[inferpilot] Route: ${route.join(' → ')}`);
// Kernel back ends: where kernel-level work goes (tuning a kernel InferPilot wrote for a feature, or a
// kernel-level performance opportunity). knowledge/kernel_backends.md describes the contract.
//   none     record the hand-off package in the report and run nothing (default)
//   geak     an interface to GEAK: the kernel lane of the GEAK checkout args.kernel_backend_dir, run by the
//            kernel liaison as an outside program through GEAK's own workflow CLI; InferPilot ships
//            nothing of GEAK
//   command  a kernel agent's CLI, run by the kernel liaison from args.kernel_backend_command
const KERNEL_BACKENDS = ['none', 'geak', 'command'];
// The geak back end's command; args.kernel_backend_command replaces it when GEAK's entry points move.
const GEAK_COMMAND = 'node {kernel_backend_dir}/interface/runtime/engine/run_workflow.mjs '
  + '{kernel_backend_dir}/kernel_workflow/kernel_lane.js --args-file {task_dir}/lane_args.json --result-file {out_dir}/result.json';
const INFERPILOT = String(RAW.inferpilot_dir || '').replace(/\/+$/, '');
if (!INFERPILOT) {
  throw new Error('args.inferpilot_dir is required: absolute path of the InferPilot checkout ' +
    '(the directory containing inferpilot.js, roles/, knowledge/ and templates/)');
}

const int = (v, d) => {
  const n = parseInt(v, 10);
  return Number.isFinite(n) && n >= 0 ? n : d;
};
const AGENT_RETRIES = Math.max(1, int(RAW.agent_retries, 3));
const TIMEOUT_GIVEN = RAW.agent_timeout_ms != null && String(RAW.agent_timeout_ms).trim() !== '';
const AGENT_TIMEOUT_MS = int(RAW.agent_timeout_ms, 3 * 3600 * 1000);
// Roles that run whole suites or benchmarks, and the issue reproduction (soaks, one arm per commit or
// configuration), get twice the default, unless a timeout is given.
const LONG_ROLES = new Set(['verify_engineer', 'perf_engineer', 'investigator']);
const LONG_CALLS = new Set(['issue_triager:reproduce']);
// A longer limit InferPilot gave a call that showed it needs one (callWithTime); never past a given timeout.
const GRANTED_MS = {};
// The limit a call has before anything is granted.
const defaultTimeout = (role, sub) => (!TIMEOUT_GIVEN && (LONG_ROLES.has(role) || LONG_CALLS.has(`${role}:${sub}`))
  ? 2 * AGENT_TIMEOUT_MS : AGENT_TIMEOUT_MS);
const timeoutFor = (role, sub) => GRANTED_MS[`${role}:${sub}`] || GRANTED_MS[role] || defaultTimeout(role, sub);
// What a role is told of its limit: 0 only when there is none.
const minutes = (ms) => (ms > 0 ? Math.max(1, Math.floor(ms / 60000)) : 0);
// The same to a hundredth of a minute, for a role that keeps a part of its limit in reserve: a limit
// rounded up can put the reserve's start before the call's.
const exactMinutes = (ms) => (ms > 0 ? Math.max(0.01, Math.round(ms / 600) / 100) : 0);
// A Verify round is not asked again by the engine, under what is left of the same limit: an answer of
// its that cannot be used goes to call()'s next attempt, which has a limit of its own and is told to
// check first what the one before left. A unit gate goes to the call that finishes it (UNIT_ONCE).
const ONE_SESSION = { schemaRetries: 0 };
// More time for a call (callWithTime) is at most this many times its limit.
const MAX_GRANT = 2;
// A Verify round with G3 is the exception. G3 is one test of more than 48 hours, and its estimate counts it
// twice, the run and the control a failure would need (verify_engineer.md): about 6 days, which no multiple of
// a 6-hour limit reaches. The task asked for G3 (stress), so the round gets the limit it asks for, up to
// this much, and the user is not asked for a second switch (agent_timeout_ms) to make the first one work.
const STRESS_ROUND_MS = 7 * 24 * 3600 * 1000;
const ATTENTION = []; // state a human must clean up before anything else runs there (R.attention)
const TIMED_OUT = { timedOut: true };
const TIMED_OUT_CALLS = new Set(); // labels of calls that timed out: their agents may still be running
let PHASE = '';
let curatorSilent = false; // the curator gave no answer: what it did to knowledge/ is not known
const cfg = (o) => Object.entries(o)
  .filter(([, v]) => v !== '' && v != null && !(Array.isArray(v) && v.length === 0))
  .map(([k, v]) => `- ${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`)
  .join('\n');

// ---------------------------------------------------------------------------
// Structured outputs. The role files describe every field; these schemas keep
// the fields this script branches on mandatory.
// ---------------------------------------------------------------------------
const S = (props, required) => ({ type: 'object', properties: props, required: required || [] });
const str = { type: 'string' };
const bool = { type: 'boolean' };
const num = { type: 'number' };
const obj = { type: 'object' };
const arr = (items) => (items ? { type: 'array', items } : { type: 'array' });
const strs = arr(str);
// A word for a POSIX shell, in a command the user is given to paste.
const shq = (s) => (/^[\w@%+=:,./-]+$/.test(String(s)) ? String(s) : `'${String(s).replace(/'/g, "'\\''")}'`);

// ---------------------------------------------------------------------------
// The task definition (templates/task_definition.md): the fields that define a task, named as the
// arguments are. A request in plain words, or a definition with gaps, becomes a complete one in the
// Intake phase before anything runs; operator settings (inferpilot_dir, exp_root, budgets, review_model)
// stay outside it.
// ---------------------------------------------------------------------------
const TASK_KEYS = ['mode', 'task', 'goal', 'framework', 'framework_dir', 'model_path', 'platform', 'gpu_ids',
  'container', 'workload', 'server_script', 'client_script', 'accuracy_script', 'output_script', 'text_model', 'harness', 'apply_prs',
  'sources', 'since',
  'stop_after', 'resume_from', 'run_dir',
  'auto_approve_design', 'held_out', 'guards', 'sweep', 'tune', 'stress',
  'kernel_backend', 'kernel_backend_dir', 'kernel_backend_command', 'kernel_budget', 'rescan', 'upstream_repos',
  'image', 'image_ok', 'bisect_fixed', 'confirm_leads', 'reported_on'];
// '' is accepted for the enums so an undecided field costs no schema retry; pick() drops it.
const TASK_DEF = S({
  mode: { type: 'string', enum: [...MODES, ''] },
  task: str,
  goal: str,
  framework: str,
  framework_dir: str,
  model_path: str,
  platform: str,
  gpu_ids: str,
  container: str,
  workload: { type: ['object', 'string'] },
  server_script: str,
  client_script: str,
  accuracy_script: str,
  output_script: str,
  harness: { type: ['object', 'string'] },
  apply_prs: strs,
  sources: strs,
  since: str,
  stop_after: str,
  resume_from: str,
  run_dir: str,
  kernel_backend: { type: 'string', enum: [...KERNEL_BACKENDS, ''] },
  kernel_backend_dir: str,
  kernel_backend_command: str,
  // set only when the request asks for the gate: true or false, as a word too; any other value ("yes", 1)
  // is asked for again, since it would be read as off and the run would leave the gate out. The caller's own
  // word reaches the Intake as true or false, whatever it was written as (intakeStage): copied, it matches
  stress: { enum: [true, false, 'true', 'false', ''] },
});
const INTAKE = S({
  status: { type: 'string', enum: ['ready', 'needs_input', 'rejected'] },
  task_def: TASK_DEF,
  provenance: obj,
  assumptions: strs,
  questions: arr(S({ field: str, question: str, why: str, options: arr(), default: {} }, ['field', 'question', 'why'])),
  reason: str,
  summary: str,
}, ['status', 'task_def', 'questions']);

const pick = (o, keys) => Object.fromEntries(keys.filter((k) => o && o[k] != null && o[k] !== '').map((k) => [k, o[k]]));
const asObject = (v) => {
  if (v && typeof v === 'object') return v;
  try {
    const o = JSON.parse(String(v || ''));
    return o && typeof o === 'object' ? o : {};
  } catch (e) {
    return {};
  }
};
// The user's word on what the model of a fix is (text_model): true when it answers text questions, false when it
// answers none, null when it says neither. A word is a boolean or a string: an array or an object that reads
// "true" once it is made a string is not what the user said, and is asked about (missingFields).
const modelWord = (v) => {
  const said = typeof v === 'boolean' || typeof v === 'string' ? String(v).trim().toLowerCase() : '';
  return said === 'true' ? true : said === 'false' ? false : null;
};
// Only what the caller gave counts, the field or, where the field says neither, the answer: the word is there
// to correct Setup, which judges by the model's files and the command that serves it.
const callersModelWord = (raw) => (modelWord(raw.text_model) === null ? modelWord(asObject(raw.answers).text_model)
  : modelWord(raw.text_model));
// The task's word on G3 (stress), read as that word is: true or false, as a boolean or as the word with blanks
// around it, and null for anything else. One reading for the check of the definition, for the questions that
// follow from the gate and for the gate itself: " true " is on wherever it is read, and a list or an object
// that reads "true" once it is made a string turns nothing on.
const stressWord = modelWord;
// Whose word the definition's stress is, in the words of a provenance: given (the field, set in the call), user
// (an answer) or inferred (what the Intake read from the words of a request), in the order the definition takes
// them (intakeStage); '' where the definition has none. The run says this itself, and the Intake's account of it
// is not taken: the Intake is a model, and whose word started a load of more than two days is not left to it.
const stressFrom = (def, given, answers) => (!('stress' in def) ? '' : 'stress' in given ? 'given' : 'stress' in answers ? 'user' : 'inferred');
// Where each field came from is the Intake's to say (provenance), but for stress, which is the run's.
const sourced = (provenance, def, given, answers) => {
  const from = stressFrom(def, given, answers);
  const others = Object.fromEntries(Object.entries(provenance || {}).filter(([k]) => k !== 'stress'));
  return from ? { ...others, stress: from } : others;
};
// What the run says of that word in its log, before anything starts.
const STRESS_SAID = {
  given: 'set in the call',
  user: 'set by an answer',
  inferred: "read by the Intake from the request, a model's reading and not the user's word",
};
// The pull requests a task names for the run to apply (apply_prs), as the words they were given in. The user's
// word is what the caller gave: the field or, where the field is blank, the answer. What the Intake read into a
// request is its reading, not that word (existingFix).
const prWords = (v) => (Array.isArray(v) ? v : [v]).map((p) => String(p == null ? '' : p).trim()).filter(Boolean);
function namedPrs() {
  const field = prWords(RAW.apply_prs);
  const said = field.length ? field : prWords(asObject(RAW.answers).apply_prs);
  return { said, read: said.length ? [] : prWords(A.apply_prs) };
}
// The pull requests the user's own word approves: the ones the field or an answer names. None where that word
// says "none" as well: it names a pull request and refuses all of them at once, decides nothing, and is asked
// about (existingFix), so nothing runs on it before then. Never what the Intake read into a request.
function approvedPrs() {
  const { said } = namedPrs();
  return said.some((w) => /^"?none"?$/i.test(w)) ? [] : said.map((p) => prRef(p)).filter(Boolean);
}
// A pull request as a task names it: #50231, 50231, PR 50231, <owner>/<repo>#50231 or its URL. A word that names
// its repository keeps it (<owner>/<repo>#<n>), through the lookup and the choice: its number alone names
// another pull request in the framework's repository, and a word given for the one would run the other. The
// run does not know which repository is the framework's: Classify does, and says where each pull request is.
const prRef = (p) => {
  const bare = /^(?:pr\s*|pull request\s*)?#?(\d+)$/i.exec(p);
  if (bare) return `#${bare[1]}`;
  const m = /^https?:\/\/github\.com\/([^/\s]+\/[^/\s]+)\/pull\/(\d+)(?:[/?#]\S*)?$/i.exec(p) || /^([\w.-]+\/[\w.-]+)#(\d+)$/.exec(p);
  return m ? `${m[1]}#${m[2]}` : '';
};
// Whether a pull request Classify returned (pr: #<n>, repo: where it is) is the one a reference names.
const samePr = (ref, p) => {
  const at = ref.lastIndexOf('#');
  const repo = ref.slice(0, at).toLowerCase();
  return p.pr === ref.slice(at) && (!repo || p.repo === repo);
};
const TASK_PROMPTS = {
  feature: 'Which upstream PR, design or paper should be brought to AMD (URL)?',
  issue: 'Which issue (URL or <repo>#<n>)?',
  ci: 'Which CI job or Failure Tracker cluster (URL, or tracker issue and cluster)?',
  perf: 'Which performance goal (model, metric, target)?',
};

// The phases each mode can stop after; a stop_after outside them would be ignored and the task would
// run to its end.
const STOP_PHASES = {
  feature: ['Setup', 'Spec', 'Recon', 'Design', 'Implement', 'Kernel', 'Verify', 'Performance', 'Review'],
  issue: ['Setup', 'Triage', 'Reproduce', 'Diagnose', 'Implement', 'Kernel', 'Verify', 'Performance', 'Review'],
  ci: ['Setup', 'Classify', 'Bisect', 'Implement', 'Kernel', 'Verify', 'Performance', 'Review'],
  perf: ['Setup', 'Profile', 'Plan', 'Implement', 'Kernel', 'Verify', 'Performance', 'Review'],
  scan: ['Collect'],
};
// The phases of an issue or a ci task that come before its fix: a run that stops after one of them changes no
// code, and has no fix for G2 or G5 to measure.
const BEFORE_A_FIX = {
  issue: ['setup', 'triage', 'reproduce', 'diagnose'],
  ci: ['setup', 'classify', 'bisect'],
};
// What a run of each mode can be resumed from (resume_from): Implement, where a feature stopped at Design and a
// human has approved its design; Verify, where a run's Verify ended without a result. A mode that is not here
// has nothing to resume.
const RESUMABLE = {
  feature: ['implement', 'verify'],
  perf: ['verify'],
};

// The answer that takes InferPilot's template (templates/harness/) for a script the user does not have.
const TEMPLATE = 'template';
const isTemplate = (v) => String(v || '').trim().toLowerCase() === TEMPLATE;

// What InferPilot's client runs is the task's to give: two lengths and a concurrency, in workload (isl, osl, conc)
// or in harness (ISL, OSL, CONCURRENCY), as scripts/harness.py takes them. One the task leaves out would come
// from the feature's source or from the template: a load nobody chose. A workload given in words is the
// director's to turn into the three, and cannot be read here.
const TEMPLATE_LOAD = { isl: ['ISL', 'input length'], osl: ['OSL', 'output length'], conc: ['CONCURRENCY', 'concurrency'] };
function templateLoadGaps(a) {
  const workload = asObject(a.workload);
  if (typeof a.workload === 'string' && a.workload.trim() && !Object.keys(workload).length) return [];
  const harness = asObject(a.harness);
  const given = (v) => v != null && String(v).trim() !== '';
  return Object.keys(TEMPLATE_LOAD).filter((k) => !given(workload[k]) && !given(harness[TEMPLATE_LOAD[k][0]]));
}
// The same in words, for a question: what the task says of the load InferPilot's client runs.
const loadGapWords = (gaps) => (gaps.length < Object.keys(TEMPLATE_LOAD).length
  ? `gives no ${gaps.map((k) => TEMPLATE_LOAD[k][1]).join(' and no ')} for it` : 'names none');

// The question for the script that stands in for gsm8k where a model answers no text questions (output_script).
const OUTPUTS_ASK = "Which script compares the model's outputs for G2 (absolute path)? It puts its own inputs to the server at PORT, the "
  + 'same inputs with the same seeds in every run, and writes each output to OUT_DIR; with BASE_DIR set, the directory its run on the '
  + 'base wrote to, it compares its outputs with those and exits non-zero when they differ by more than it tolerates. InferPilot has '
  + 'no template for it.';

// What a definition still lacks before its mode can start; every gap is a question for the user.
function missingFields(a) {
  const qs = [];
  const ask = (field, question, why, options) => qs.push({ field, question, why, ...(options ? { options } : {}) });
  const mode = String(a.mode || '').trim().toLowerCase();
  if (!MODES.includes(mode)) {
    ask('mode', 'Which kind of task is this?', 'every phase after Intake depends on the mode', MODES);
    return qs;
  }
  if (mode !== 'scan' && !a.task) ask('task', TASK_PROMPTS[mode], 'it is the source of truth the run works from');
  if (mode !== 'scan' && !a.framework_dir) {
    ask('framework_dir', 'Which framework checkout should InferPilot take the code from (absolute path)?',
      'Setup clones the task\'s own working copy from it');
  }
  if ((mode === 'feature' || mode === 'perf') && !a.model_path) {
    ask('model_path', 'Which model should the baseline and the gates run (local path)?', 'Setup runs the baseline on it');
  }
  if (mode === 'perf' && !a.workload) {
    ask('workload', 'Which fixed workload should every measurement use (input/output lengths, concurrency, dataset)?',
      'performance numbers count only on a workload fixed before any profile is read');
  }
  if ((mode === 'feature' || mode === 'perf') && !a.server_script) {
    ask('server_script', 'Which script starts the server for the baseline (absolute path)? It must pass --port $PORT and $EXTRA_ARGS '
      + `to the server. Or ${TEMPLATE}: InferPilot's, after the model's sglang cookbook recipe.`,
      'every arm, baseline and feature, is launched with it: the feature arm adds its flags through EXTRA_ARGS', [TEMPLATE]);
  }
  // G5 measures every feature against the baseline, whether it claims a gain or not (validation_doctrine.md, G5 for
  // a feature), and every perf task: both name the client that measures. A feature is measured on its source's
  // scenarios, which InferPilot's client need not reproduce; a perf task's workload is the user's own, which it runs.
  if ((mode === 'perf' || mode === 'feature') && !a.client_script) {
    const feature = mode === 'feature';
    const onTemplate = feature ? " (give the workload with it), which never stands for the gain of the feature's source: on it G5 judges "
      + 'only that the feature is no slower than the baseline' : '';
    ask('client_script', `Which script runs the ${feature ? "feature's scenarios" : 'workload'} against the server (absolute path)? `
      + `It reads PORT and writes its logs to OUT_DIR. Or ${TEMPLATE}: InferPilot's sglang serving benchmark on the workload${onTemplate}.`,
      feature ? 'G5 measures every feature against the baseline with it, unchanged: the gain it claims, or no slowdown when it claims none'
        : 'it is the benchmark: every performance measurement runs it unchanged', [TEMPLATE]);
  }
  // InferPilot's client runs the task's workload: a task that takes it gives the whole of it. What it leaves out
  // the template would fill with lengths or a concurrency of its own, and G5 would judge the change on them.
  // A perf task without any workload is asked for one above.
  const gaps = isTemplate(a.client_script) ? templateLoadGaps(a) : [];
  const lacks = loadGapWords(gaps);
  if ((mode === 'feature' || (mode === 'perf' && a.workload)) && gaps.length) {
    ask('workload', `Which workload should InferPilot's client run${mode === 'feature' ? ' for the feature' : ''} (input and output `
      + 'lengths, concurrency)?',
      `client_script is ${TEMPLATE}: InferPilot's serving benchmark runs the task's workload, and the task ${lacks}`);
  }
  // The user's word on what the model is, set to anything but true or false, would be read as nothing, and leave
  // Setup's word standing.
  if (BEFORE_A_FIX[mode] && a.text_model != null && a.text_model !== '' && modelWord(a.text_model) === null) {
    ask('text_model', 'Does the model answer text questions (true), or is it one that answers none, a diffusion, speech or embedding '
      + 'model (false)?', `text_model takes true or false, and ${JSON.stringify(a.text_model)} is neither: Setup's word on the model would stand`,
    ['true', 'false']);
  }
  // So with the gate's field: set to anything but true or false, it would leave the gate out without a word. It is
  // read one way wherever it is read (stressWord): by this check, by the questions below and by the gate itself
  // (STRESS). A value the check let through and the gate read another way would leave G3 out in silence, or run
  // its two days on no word of the user's.
  const stress = stressWord(a.stress);
  if (a.stress != null && a.stress !== '' && stress === null) {
    ask('stress', 'Should the run include G3, the workload stress test (one long-context stress test: the client_script, on long prompts, '
      + 'run back to back for more than 48 hours against one server)?',
      `stress takes true or false, and ${JSON.stringify(a.stress)} is neither: the run would leave the gate out`, ['true', 'false']);
  }
  // A fix that changes code the server runs is measured against the base as a feature is: G2 on gsm8k, G5 on the
  // task's client (validation_doctrine.md, G2 for a fix, G5 for a fix). An issue or a ci task that can reach a fix
  // names the model and the client for it. One that stops before the fix (stop_after) needs neither.
  const stop = String(a.stop_after || '').trim().toLowerCase();
  const fixes = !!BEFORE_A_FIX[mode] && !BEFORE_A_FIX[mode].includes(stop);
  // G3 keeps the task's performance test up for more than 48 hours, and the user asked for it: the task names the
  // server that test runs against and the client that runs it. A feature and a perf task are asked for both above;
  // an issue or a ci task is asked here: for the server on G3's account, for the client on G3's or on G5's. No
  // template is offered for either.
  const g3 = (mode === 'issue' || mode === 'ci') && stress === true;
  if (g3 && !a.server_script) {
    ask('server_script', 'Which script starts the server that G3 keeps up for more than 48 hours (absolute path)? It must pass '
      + '--port $PORT and $EXTRA_ARGS to the server.',
      'stress is on: G3 runs its client back to back against one server, which this script starts');
  }
  if ((g3 || fixes) && !a.client_script) {
    const forG3 = 'stress is on: G3 runs this client back to back against one server';
    ask('client_script', `Which script runs the workload that ${fixes ? 'G5 measures the fix on' : 'G3 keeps up for more than 48 hours'} `
      + '(absolute path)? It reads PORT and writes its logs to OUT_DIR.',
      fixes ? 'a fix that changes code the server runs is measured against the base with it: G5 shows that the fix is no slower; with '
        + `stop_after set to a phase before the fix, no client is needed${g3 ? `; ${forG3}` : ''}` : forG3);
  }
  // A task that names InferPilot's client all the same gives the workload it runs: without one the template would
  // run lengths and a concurrency of its own, which nobody asked for: for G5's judgement, or for G3's two days.
  if ((g3 || fixes) && gaps.length) {
    ask('workload', `Which workload should InferPilot's client ${fixes ? 'run for the fix' : 'keep up for G3'} (input and output `
      + 'lengths, concurrency)?',
      `client_script is ${TEMPLATE}: InferPilot's serving benchmark runs the task's workload, and the task ${lacks}`);
  }
  const kb = String(a.kernel_backend || 'none').trim().toLowerCase();
  if (!KERNEL_BACKENDS.includes(kb)) {
    ask('kernel_backend', 'Where should kernel hand-offs go?', 'the Kernel phase runs the chosen back end', KERNEL_BACKENDS);
  }
  if (kb === 'geak' && !a.kernel_backend_dir) {
    ask('kernel_backend_dir', 'Where is the GEAK checkout (absolute path)?',
      'the geak back end runs the kernel lane of that checkout as an outside program');
  }
  if (kb === 'command' && !a.kernel_backend_command) {
    ask('kernel_backend_command', 'Which command runs a kernel task (with {task_dir}, {out_dir} and {gpu_ids})?',
      'the command back end runs it for every kernel hand-off');
  }
  // implement: a feature run that stopped at Design; verify: a run whose Verify ended without a result.
  const resume = String(a.resume_from || '').trim().toLowerCase();
  const resumable = RESUMABLE[mode] || [];
  if (resume && !resumable.includes(resume)) {
    const modes = (from) => Object.keys(RESUMABLE).filter((m) => RESUMABLE[m].includes(from)).join(', ');
    ask('resume_from', resumable.length ? `resume_from in mode=${mode} supports ${resumable.map((r) => `"${r}"`).join(' and ')}: which, or drop it?`
      : `A run of mode=${mode} has nothing to resume: drop resume_from?`,
    `implement (${modes('implement')}) continues an approved design; verify (${modes('verify')}) runs Verify again on the commit a run `
      + 'verified in Implement', resumable);
  }
  if (resume && !a.run_dir) {
    ask('run_dir', resume === 'verify' ? 'Which run should Verify run again in (its run directory)?'
      : 'Which run stopped at Design (its run directory)?', 'the resumed run continues in it');
  }
  if (stop && !STOP_PHASES[mode].some((p) => p.toLowerCase() === stop)) {
    ask('stop_after', `After which phase of mode=${mode} should the run stop?`,
      `"${a.stop_after}" is not a phase of this mode; the run would ignore it and go on to the end`, STOP_PHASES[mode]);
  }
  if (fixes && !a.model_path) {
    ask('model_path', `Which model should G2 measure the fix on (local path)? ${mode === 'issue' ? "The reporter's model" : 'The model the failing test serves'}, `
      + 'when it is on this machine.',
      'a fix that changes code the server runs is measured on gsm8k against the base; with stop_after set to a phase before the fix, no model is needed');
  }
  // The fix for a model that answers no text questions is measured with the task's own output comparison:
  // InferPilot has no template for one. Whether the model is such a one is Setup's to say, and the run asks for
  // the script then (outputsLacking). What Intake can see is a value that names no script: left as it is, it
  // would win over the answer to that question, and be asked about again.
  const outputs = a.output_script == null ? '' : String(a.output_script);
  if (BEFORE_A_FIX[mode] && outputs && (!outputs.trim() || isTemplate(outputs))) {
    ask('output_script', OUTPUTS_ASK, `output_script is ${JSON.stringify(outputs)}, which names no script: InferPilot has no template for an `
      + 'output comparison. Leave it unanswered for a model that answers text questions, which G2 measures on gsm8k');
  }
  return qs;
}

// Fields the caller set win over answers, answers over what the intake inferred; the same completeness
// check then applies to every definition, from a request or not. Nothing runs before it passes.
async function intakeStage(raw) {
  const request = String(raw.request || '').trim();
  const given = pick(raw, TASK_KEYS);
  const answers = pick(asObject(raw.answers), TASK_KEYS);
  // The word on G3 is kept as the word it is, true or false, however it was written (" true ", "TRUE"): in the
  // definition the run records and hands on, and in what the Intake is given. The Intake's schema takes the word
  // in no other form: an answer that copied the caller's " true " would fail it as a whole, and the reading of
  // the request would be lost with it.
  const worded = (def) => {
    if (stressWord(def.stress) !== null) def.stress = stressWord(def.stress);
    return def;
  };
  worded(given);
  worded(answers);
  // A stop the caller set to nothing is the caller's word too: the result of a run whose stop was lifted hands
  // that on (next.rerun_with), and the stop the request's words name, which the Intake reads again, does not
  // come back over it. An answer does: an empty field is also how a value the run asked about makes room for one.
  if (typeof raw.stop_after === 'string' && !raw.stop_after.trim() && !('stop_after' in answers)) given.stop_after = '';
  // A definition that is complete starts as it is, without the Intake. There is no provenance of the Intake's
  // for its record then; the run still records where its stress came from (sourced).
  const whole = { ...answers, ...given };
  if (!request && missingFields(whole).length === 0) return { args: { ...raw, ...whole }, provenance: sourced({}, whole, given, answers) };
  enter('Intake');
  // A value of stress that is no such word is not given to the Intake, which could only copy it into an answer
  // that its schema refuses: the check below asks about it.
  const toIntake = (def) => Object.fromEntries(Object.entries(def).filter(([k, v]) => k !== 'stress' || stressWord(v) !== null));
  const res = await call('intake', 'define', { request, given: toIntake(given), answers: toIntake(answers), inferpilot_dir: INFERPILOT },
    INTAKE, 'intake');
  // What the Intake returns is its reading, and the user's word on the model (text_model) is not its to give:
  // taken from its definition, the word would go into the run's record, and from there into a follow-up or a
  // rerun as the caller's own.
  const read = worded(res && res.task_def ? pick(res.task_def, TASK_KEYS.filter((k) => k !== 'text_model')) : {});
  // Nor does the Intake ask against that word. With the caller's word that the model answers text questions, a
  // question for its output comparison is not put: an Intake that takes the model for another kind, as Setup
  // did, would stop the run before Setup hears the word.
  const asked = (res && res.status === 'needs_input' ? (res.questions || []) : [])
    .filter((q) => !(callersModelWord(raw) === true && q && q.field === 'output_script'));
  // So with the caller's word on G3, as a field or as an answer: the gate is settled, and a question of the
  // Intake's on it, put again by every rerun that reads the same request, would keep the run at its questions
  // for good. A value that is neither true nor false is no such word, and is still asked about (missingFields).
  const put = asked.filter((q) => !(stressWord({ ...answers, ...given }.stress) !== null && q && q.field === 'stress'));
  // G3 is the user's to ask for: in the field, or in the words of a request, which the Intake reads (a stress
  // test, a long-context test: intake.md). Without a request it has no words to read the gate from: what it
  // returns of stress then is on nobody's word, and is not taken. The gate's two days start on the user's alone.
  if (!request) delete read.stress;
  const merged = { ...read, ...answers, ...given };
  const questions = [...put, ...missingFields(merged).filter((q) => !put.some((a) => a.field === q.field))];
  // Where each field came from is the Intake's account, but for stress: whose word that is, the run says itself
  // (stressFrom), whatever the Intake wrote for it, in the record of a run that starts and of one that stops here.
  const provenance = sourced(res && res.provenance, merged, given, answers);
  // What the Intake assumed is in the run's log before anything starts, each line once, and the report lists the
  // same. Where it read stress from the words of a request it says so there (intake.md): a load of more than two
  // days is in the log, with the words it was read from, before it starts. That the gate is on, and whose word
  // turned it on, the run says itself where it starts (STRESS_FROM), whether the Intake wrote such a line or not.
  const assumptions = [...new Set(((res && res.assumptions) || []).map((a) => String(a == null ? '' : a).trim()).filter(Boolean))];
  assumptions.forEach((a) => log(`[inferpilot] the Intake assumes: ${a}`));
  const stopped = (status, summary, extra) => {
    log(`[inferpilot] intake: ${status} — ${summary}`);
    return { record: { mode: String(merged.mode || ''), status, stopped_at: 'Intake', run_dir: '', report_path: '',
      summary, task_def: merged, provenance, assumptions,
      phases: [{ phase: 'Intake', verdict: status, summary }], ...extra } };
  };
  if (res && res.status === 'rejected') {
    const why = res.reason || res.summary || 'outside what InferPilot does';
    return stopped('rejected', why, { reason: why, next: { say: `Outside what InferPilot does: ${why}` } });
  }
  if (questions.length) {
    // A field the caller set wins over an answer. One that is asked about all the same (a value the run cannot
    // use, or only a part of what it needs) is cleared for the next run, so that the answer takes its place.
    const rejected = Object.fromEntries(questions.filter((q) => q.field in given).map((q) => [q.field, '']));
    return stopped('needs_input', `missing: ${questions.map((q) => q.field).join(', ')}`, {
      questions,
      // null until the user answers: a run that still has it asks again rather than taking a placeholder
      next: { say: 'InferPilot needs these answers before it starts; nothing ran.', ask: questions,
        rerun_with: intakeStopHandedOn({ ...rejected, answers: Object.fromEntries(questions.map((q) => [q.field, null])) },
          merged.stop_after, raw.answers, questions) },
    });
  }
  return {
    args: { ...raw, ...merged },
    note: { phase: 'Intake', verdict: 'ready', summary: res ? (res.summary || 'task defined') : 'the intake returned nothing; started from the given fields' },
    provenance,
    assumptions,
  };
}

// sglang images carry a full-history checkout of sglang and install sglang from it in editable mode; each
// task works in it on its own branch, so what runs is what is checked out.
const IMAGE_SGLANG = '/sgl-workspace/sglang';
const START = await intakeStage(!RAW.framework_dir && String(RAW.framework || 'sglang').trim().toLowerCase() === 'sglang'
  ? { ...RAW, framework_dir: IMAGE_SGLANG } : RAW);
if (START.record) return START.record;
const A = START.args;
const MODE = String(A.mode).trim().toLowerCase();
const MAX_FIX_ROUNDS = int(A.max_fix_rounds, 2);          // extra implement rounds per work package
const MAX_INVESTIGATE = int(A.max_investigate_rounds, 3); // verify -> investigate -> verify cycles
const MAX_REVIEW = int(A.max_review_rounds, 2);           // review -> fix -> verify -> review cycles
const REVIEW_MODEL = String(A.review_model || '').trim();
const MAX_WPS = Math.max(1, int(A.max_work_packages, 12));
const STOP_AFTER = String(A.stop_after || '').trim().toLowerCase();
const IMAGE_WANTED = String(A.image || '').trim();  // the image the task asks for; empty: the newest daily one
const IMAGE_OK = A.image_ok === true || String(A.image_ok).toLowerCase() === 'true';
const AUTO_APPROVE_DESIGN = !(A.auto_approve_design === false || String(A.auto_approve_design).toLowerCase() === 'false');
// Performance checks beyond the task's own workload and goal, each off unless the task asks for it.
const on = (v) => v === true || String(v).toLowerCase() === 'true';
const HELD_OUT = on(A.held_out);
const GUARDS = on(A.guards);
const SWEEP = on(A.sweep);
const TUNE = on(A.tune);
const APPLY_PRS = (Array.isArray(A.apply_prs) ? A.apply_prs : (A.apply_prs ? [A.apply_prs] : [])).map(String);
const BISECT_FIXED = on(A.bisect_fixed);
// The user's word on what the model of a fix is (callersModelWord): null when the caller did not say.
const MODEL_WORD = callersModelWord(RAW);
// Set by Setup where that word made the model one that answers text questions and Setup took it for one that
// answers none: the run then asks for no output comparison, on the word alone, and Verify holds it to gsm8k.
let wordAgainstSetup = false;
// The correctness gate that takes days, off unless the task asks for it: G3, the workload stress test, one
// long-context load of more than 48 hours (the task's client on long prompts: validation_doctrine.md). On only
// for the word the check of the definition read as true (stressWord, missingFields).
const STRESS = stressWord(A.stress) === true;
// Whose word turned it on (stressFrom): given, user or inferred, in a run that has a Verify to run G3 in. The run
// says it in its log before anything starts, and the report, alone of the roles, is given it to say with the
// gate's verdict; the result records it for every definition (provenance.stress). A scan runs no Verify, and
// says nothing of a stress it was given.
const STRESS_FROM = STRESS && (ROUTES[MODE] || []).includes('Verify') ? START.provenance.stress : '';
// One task per machine (scripts/run_lock.py): a run that wrote nothing in its run directory for twice
// its longest agent call, one given the most time it can get, has died, and its lock may be taken over.
// With stress on that call is a Verify round with G3, unless the user gave a timeout: that stays the limit.
const MAX_CALL_MS = TIMEOUT_GIVEN ? AGENT_TIMEOUT_MS : STRESS ? STRESS_ROUND_MS : MAX_GRANT * 2 * AGENT_TIMEOUT_MS;
const LOCK_IDLE_HOURS = MAX_CALL_MS > 0 ? Math.ceil((2 * MAX_CALL_MS) / 3600000) : 24;
// leads cost GPU time only when asked: by default Spinoff lists them and runs nothing
const CONFIRM_LEADS = on(A.confirm_leads);
const RESUME = String(A.resume_from || '').trim().toLowerCase();
// The route this run logs: one resumed from Verify passes Setup, then Verify and what follows.
const routeOf = () => (RESUME === 'verify' ? ['Setup', ...ROUTES[MODE].slice(ROUTES[MODE].indexOf('Verify'))] : ROUTES[MODE]);
const EXP_ROOT = String(A.exp_root || `${INFERPILOT}/exp`).replace(/\/+$/, '');
const KERNEL_BACKEND = String(A.kernel_backend || 'none').trim().toLowerCase();
const KERNEL_BACKEND_DIR = String(A.kernel_backend_dir || '').replace(/\/+$/, '');
// Context handed to every agent; artifact paths are added as phases produce them.
const C = {
  mode: MODE,
  task: A.task ? (typeof A.task === 'string' ? A.task : JSON.stringify(A.task)) : '',
  inferpilot_dir: INFERPILOT,
  exp_root: EXP_ROOT,
  framework: String(A.framework || 'sglang'),
  framework_dir: String(A.framework_dir || ''),
  model_path: String(A.model_path || ''),
  platform: String(A.platform || ''),
  gpu_ids: String(A.gpu_ids || ''),
  container: String(A.container || ''),
  workload: A.workload ? (typeof A.workload === 'string' ? A.workload : JSON.stringify(A.workload)) : '',
  server_script: String(A.server_script || ''),
  client_script: String(A.client_script || ''),
  accuracy_script: String(A.accuracy_script || ''),
  output_script: String(A.output_script || '').trim(),
  harness: A.harness ? (typeof A.harness === 'string' ? A.harness : JSON.stringify(A.harness)) : '',
  // feature, perf: the pull requests the task names, which Setup records in run.json with the rest of what the run
  // measures with, and a run resumed from Verify is held to (MEASURED). Not for an issue or a ci task. There the
  // field is the word to run a pull request's code on this machine, and what the Intake read into a request is
  // not that word: the roles of such a run are given the ones the task names, to look up (named_prs), and the
  // ones the user's own word approves (approved_prs), below, and never the field itself.
  ...(MODE === 'feature' || MODE === 'perf' ? { apply_prs: APPLY_PRS } : {}),
  goal: String(A.goal || ''),
  // The model and launch configuration the report puts the task's problem on, where the task says: the result of
  // a run that found its problem on another one sets it for the run after it (afterMismatch, next.start). Setup
  // works before Triage and is given nothing else of the report: it chooses the GPUs and writes the launch for it.
  reported_on: String(A.reported_on || '').trim(),
  held_out: HELD_OUT,
  guards: GUARDS,
  sweep: SWEEP,
  tune: TUNE,
  stress: STRESS,
  confirm_leads: CONFIRM_LEADS,
  assumptions: START.assumptions || [],
  kernel_backend: KERNEL_BACKEND,
  kernel_backend_dir: KERNEL_BACKEND_DIR,
  kernel_backend_command: String(A.kernel_backend_command
    || (KERNEL_BACKEND === 'geak' ? GEAK_COMMAND.split('{kernel_backend_dir}').join(KERNEL_BACKEND_DIR) : '')),
  kernel_budget: String(Math.max(1, int(A.kernel_budget, 6))),
  lock_idle_hours: String(LOCK_IDLE_HOURS),
  run_dir: '',
  resume_run_dir: String(A.run_dir || ''),
  resume_from: RESUME,
  // issue, ci: the pull requests the task or the request names for verification, for Triage or Classify to look
  // up (existingFix)
  named_prs: MODE === 'ci' || MODE === 'issue' ? [...namedPrs().said, ...namedPrs().read].map((p) => prRef(p)).filter(Boolean) : [],
  // issue: the ones the user's own word names (the field, or an answer), and not what the Intake read into a
  // request. Their code may run on this machine: a reproduction on a reporter's commit that is a pull request's
  // head runs only for one of these (issue_triager.md, PHASE=reproduce)
  approved_prs: MODE === 'issue' ? approvedPrs() : [],
  branch: String(A.branch || ''),
  worktree: String(A.worktree || ''),
};

// Run record returned to the caller.
const R = {
  mode: MODE,
  status: 'running',
  stopped_at: '',
  run_dir: '',
  report_path: '',
  summary: '',
  task_def: pick(A, TASK_KEYS), // the definition this run started from
  provenance: START.provenance || {}, // per field: given | user | inferred | default
  assumptions: START.assumptions || [],
  phases: START.note ? [START.note] : [], // {phase, verdict, summary}
  done: [],            // verified work packages {wp, commit, evidence}
  handoffs: [],        // {id, owner: kernel_workflow | hyperloom, source, status, ...}
  known_issues: [],    // pre-existing failures proven by a same-pattern baseline control
  leads: [],           // problems a role met that are not this task's, not yet checked on the base commit
  spinoffs: [],        // per known issue or lead: tracked upstream, drafted as an issue, or unconfirmed
  knowledge_updates: [],
  attention: ATTENTION, // state a human must clean up before anything else runs there
};

function note(phaseTitle, verdict, summary) {
  R.phases.push({ phase: phaseTitle, verdict, summary: String(summary || '').slice(0, 600) });
}

// A stop the control file asks for "now" takes effect at the next phase boundary, wherever the route
// goes from there (Verify into Investigate as well); the closing phases always run.
class StopRequested extends Error {}
const CLOSING = new Set(['Spinoff', 'Reply', 'Report']);
function enter(title) {
  if (PHASE && !CLOSING.has(title) && liveStopAfter() === 'now') throw new StopRequested(PHASE);
  PHASE = title;
  phase(title);
}
// Under runtime/run.mjs, control() returns the run's control file, read at every phase boundary: its
// stop_after replaces the argument's while the run goes on, and "now" stops after the phase that is ending.
// The Workflow tool has no control global.
let stopAfterNow = STOP_AFTER;
let stopAfterSeen = STOP_AFTER;
// The stops the route has checked: one named there holds only if the run checks it again (a repair loop
// may; Spec never comes back). `at` is the stop being checked now, which is not behind the run.
const STOPS_PASSED = new Set();
function liveStopAfter(at = '') {
  if (typeof control !== 'function') return STOP_AFTER;
  let c = null;
  try {
    c = control();
  } catch { /* an unreadable file changes nothing */ }
  const s = c && typeof c.stop_after === 'string' ? c.stop_after.trim().toLowerCase() : stopAfterNow;
  if (s !== stopAfterSeen) {
    stopAfterSeen = s;
    const phaseName = (STOP_PHASES[MODE] || []).find((p) => p.toLowerCase() === s);
    const known = s === '' || s === 'now' || !!phaseName;
    const why = !known ? ` is not a phase of mode=${MODE}; the stop stays ${stopAfterNow || '(none)'}`
      : phaseName && s !== at && STOPS_PASSED.has(s) ? `; the run is past ${phaseName} and stops there only if it comes back to it` : '';
    log(`[inferpilot] control: stop_after=${s || '(none)'}${why}`);
    if (known) stopAfterNow = s;
  }
  return stopAfterNow;
}
const stopHere = (title) => {
  const t = title.toLowerCase();
  const s = liveStopAfter(t);
  STOPS_PASSED.add(t);
  return s !== '' && (s === 'now' || s === t);
};
// The same check where the verify, review and PR repair loops end a phase again: a stop named while the
// run is in such a loop ends the run there, as the route's own checks do on its first pass.
const stopAt = (title) => (stopHere(title) ? { ok: false, stopped: true, at: title } : null);
const ended = (r, at) => finish(r.stopped ? 'stopped' : 'blocked', r.at || at);

// A root cause in an AMD component outside the framework (aiter, MoRI, ROCm, the ROCm build of PyTorch) is that
// component's to fix: the role that found it drafts the issue for its repository, and a human files it
// (issue_triage.md §5, ci_triage.md §3). Records it, with what the role said besides the root cause (what the
// reporter can do meanwhile, why no workaround serves), which the reply and the report relay; returns what the
// answer lacks, or ''.
function componentCause(found, said) {
  const component = String((found || {}).component || '').trim().toLowerCase();
  if (!COMPONENTS.includes(component)) return '';
  const draft = String(found.component_issue_path || '').trim();
  if (!draft) return `the root cause is in ${component}, and no issue was drafted for its repository`;
  C.component_issue = R.component_issue = { component, draft_path: draft, summary: String(said || '').trim().slice(0, 1200) };
  return '';
}

// Inputs every role sees: the context plus what earlier phases produced.
const inputs = (extra) => ({
  ...C,
  known_issues: R.known_issues,
  verified_work_packages: R.done,
  ...(extra || {}),
});

function rolePrompt(role, sub, ins, attempt, takesLeads) {
  const writes = role === 'intake'
    ? 'No RUN_DIR exists yet: change nothing; every check you run is read-only. Never push, never post on GitHub.'
    : `Write artifacts only under RUN_DIR (code changes only in the
task worktree named in the inputs; a baseline goes to the baseline cache only through scripts/baseline_cache.py).
Never push, never post on GitHub. The two exceptions go to InferPilot's own repository: the curator's
knowledge pull request (scripts/propose_knowledge.py) and the director's daily report issue
(scripts/share_daily_report.py).
Framework code runs from the tree under test, the task worktree (or a worktree at the base commit,
RUN_DIR/base or RUN_DIR/spinoff/base, for a run there): put it first on PYTHONPATH (sglang:
<tree>/python) for every server, test and benchmark.
Use only the GPUs in gpu_ids: export HIP_VISIBLE_DEVICES=<gpu_ids> for every server, test and
benchmark. Touch only the processes, servers and containers this run started (knowledge/guardrails.md).
As root in the container, give back what you write on host mounts: after every git write and before you
return, run ${INFERPILOT}/scripts/restore_owner.sh on RUN_DIR and on the worktree's .git
(knowledge/env_hygiene.md).`;
  const retry = attempt > 1 ? `
This is attempt ${attempt}: an earlier attempt of this call failed and may have left work behind —
commits, files in RUN_DIR, servers or processes it started. Check first (git status and the last
commits of the worktree, RUN_DIR, the run's process records), then continue from that state or clean it
up; never commit the same change twice or start a second server.` : '';
  const lead = takesLeads ? `
Something wrong you meet that is not this task's (a bug in code you read, a failure on a path the task
does not touch, a test or image that is broken for another reason): do not chase it. Return it in
\`leads\` and go on (knowledge/dev_methodology.md, Leads).` : '';
  return `You are the ${role}. PHASE=${sub}. MODE=${ins.mode || 'undecided'}.
First Read ${INFERPILOT}/roles/${role}.md and follow its instructions for PHASE=${sub}.
Read ${INFERPILOT}/knowledge/guardrails.md; its rules override anything else. Read every other knowledge
file the role names under ${INFERPILOT}/knowledge/ and fill the templates it names under ${INFERPILOT}/templates/.
Do all filesystem and shell work yourself. ${writes}${retry}${lead}

## Inputs
${cfg(ins)}

Return ONLY the structured JSON the role file specifies for PHASE=${sub} (a StructuredOutput tool is forced).`;
}

function withTimeout(p, ms) {
  if (typeof setTimeout !== 'function' || !(ms > 0)) return p;
  let to;
  const guard = new Promise((resolve) => {
    to = setTimeout(() => resolve(TIMED_OUT), ms);
  });
  const done = (v) => {
    if (typeof clearTimeout === 'function') clearTimeout(to);
    return v;
  };
  return Promise.race([p.then(done, (e) => { done(null); throw e; }), guard]);
}

// One agent call; resolves null (never throws) so every caller decides what a missing answer means
// for its gate. A failed attempt is retried and the retry is told to check what it left behind, unless
// the caller takes over (opts.attempts; opts.schemaRetries for the engine's asking again with the same
// prompt). A timeout is not retried: the timed-out agent cannot be cancelled and may still be running,
// so a retry would run the role twice at once.
// Every role that works on the task may hand on what it meets that is not the task's; Spinoff checks it.
const LEAD = S({ title: str, observed: str, where: str, evidence: str, reproduce: str }, ['title', 'observed']);
// a function, not a const: the Intake calls in before MODE and the consts below exist. Spinoff and what
// runs after it take none: nothing would hand their leads on.
function takesLeads(role, sub) {
  if (['intake', 'scout', 'dispatcher', 'curator'].includes(role)) return false;
  return MODE !== 'scan' && !(role === 'director' && sub === 'report')
    && !(role === 'issue_triager' && (sub === 'spinoff' || sub === 'reply')) && !(role === 'reviewer' && sub === 'reply');
}
const withLeads = (schema) => (schema && schema.type === 'object'
  ? { ...schema, properties: { ...schema.properties, leads: arr(LEAD) } } : schema);

// The commit the task branch is at, as the implementer last said it: a package's commit, or where a rollback left
// the branch. '' while that is not known (a rollback that gave no answer). G2's numbers are held to it
// (g2Unsound), and not to the last package on the verified list: a kernel that was reverted is off that list,
// and the branch is at its revert, a commit of its own. A run resumed from Verify has no implementer's answer:
// it is at the commit its resume found the branch at, the one the run's last Verify round ran on (resumeVerify).
let branchTip = '';
function branchMoved(sub, r) {
  if (sub === 'rollback') branchTip = String((r && r.reset_to) || '').trim();
  else if (sub === 'implement' && r && String(r.commit || '').trim()) branchTip = String(r.commit).trim();
}
async function call(role, sub, ins, schema, label, opts) {
  const r = await callRole(role, sub, ins, schema, label, opts);
  if (role === 'implementer') branchMoved(sub, r);
  return r;
}
async function callRole(role, sub, ins, schema, label, opts) {
  const lbl = label || `${role}:${sub}`;
  const ms = timeoutFor(role, sub);
  const leads = takesLeads(role, sub);
  const { attempts = AGENT_RETRIES, ...agentOpts } = opts || {};
  for (let attempt = 1; attempt <= attempts; attempt++) {
    // Each attempt has a timeout of its own, and a role told its limit gets the moment it ends.
    const told = ins.time_limit_min > 0 && ms > 0
      ? { ...ins, deadline_utc: new Date(Date.now() + ms).toISOString() } : ins;
    try {
      const r = await withTimeout(agent(rolePrompt(role, sub, told, attempt, leads),
        { label: lbl, phase: PHASE, schema: leads ? withLeads(schema) : schema, ...agentOpts }), ms);
      if (r === TIMED_OUT) {
        const min = Math.round(ms / 60000);
        log(`  [inferpilot] ${lbl} timed out after ${min} min; not retried`);
        TIMED_OUT_CALLS.add(lbl);
        ATTENTION.push({ call: lbl, issue: `timed out after ${min} min and may still be running: check its servers and GPUs before reusing them` });
        return null;
      }
      if (r) {
        if (leads && Array.isArray(r.leads)) {
          for (const l of r.leads) if (l && l.title) R.leads.push({ ...l, from: lbl });
        }
        return r;
      }
      log(`  [inferpilot] ${lbl} returned nothing (attempt ${attempt}/${attempts})`);
    } catch (e) {
      log(`  [inferpilot] ${lbl} failed (attempt ${attempt}/${attempts}): ` +
        String(e && e.message ? e.message : e).slice(0, 200));
    }
  }
  return null;
}

// A call that stopped before work that would not fit runs again, once, with the limit it asked for, up
// to MAX_GRANT times its own (needs: its needs_min, 0 when it ended for any other reason); nobody is
// asked to choose a time. A timeout the user gave stays the limit. ins(limit, earlier) builds the
// inputs, earlier the answer of the call before more time; schemaAgain, when given, checks that call's
// answer. mostMs, when given, is the most the call may have, whatever its limit is: a Verify round with G3
// (STRESS_ROUND_MS). It is the whole of it: a round that was given six days is not given twelve by the next one.
// Returns the answer, the earlier one, and with needs set, what it still needs.
async function callWithTime({ role, sub, grantKey, what, label, schema, schemaAgain, ins, needs: needsOf, opts, mostMs = 0 }) {
  let earlier = null;
  for (let again = false; ; again = true) {
    const limit = minutes(timeoutFor(role, sub));
    const r = await call(role, sub, ins(limit, earlier), again && schemaAgain ? schemaAgain : schema,
      `${label}${again ? '+time' : ''}`, opts);
    const needs = limit && r ? Math.ceil(Number(await needsOf(r)) || 0) : 0;
    if (!needs) return { r, earlier };
    if (again || TIMEOUT_GIVEN) return { r, earlier, needs, limit, short: again ? 'the limit it asked for' : 'agent_timeout_ms' };
    // past it, the run lock's idle window (MAX_CALL_MS) no longer covers the call: a human gives a timeout
    const most = mostMs > 0 ? minutes(mostMs) : MAX_GRANT * limit;
    if (needs > most) {
      return { r, earlier, needs, limit, short: mostMs > 0 ? `more than the ${most} min a round with G3 can have`
        : `more than ${MAX_GRANT} times its limit` };
    }
    const grant = Math.max(needs, limit);
    // The role's other calls take a grant as theirs (grantKey: a GPU check, the check on the latest main, after a
    // Verify round). What a call gets beyond any ordinary grant is that call's alone (mostMs: the days of G3): one
    // of the others that stalls would hold the run for days, and none of them runs G3.
    const ordinary = MAX_GRANT * minutes(defaultTimeout(role, sub));
    if (mostMs > 0 && grant > ordinary) {
      GRANTED_MS[`${role}:${sub}`] = grant * 60000;
      GRANTED_MS[grantKey] = Math.max(GRANTED_MS[grantKey] || 0, ordinary * 60000);
    } else {
      GRANTED_MS[grantKey] = grant * 60000;
    }
    note(PHASE, 'more_time', `${what} needs ${needs} min and had ${limit}: run again with a ${grant}-min limit`);
    earlier = r;
  }
}

// Schemas of the phases after Intake (the helpers are defined above).
const WP = S({
  id: str,
  goal: str,
  kind: { type: 'string', enum: ['framework', 'kernel', 'test', 'docs', 'apply_pr'] },
  files: strs,
  test: str,
  depends_on: strs,
}, ['id', 'goal', 'test']);
const WPS = arr(WP);

const SETUP = S({
  lock: { type: 'string', enum: ['acquired', 'busy', 'skipped'] }, // skipped: stopped at the image check, nothing created
  image: obj, // {current, wanted, verdict} when the image check stops the run
  run_dir: str,
  baseline_status: { type: 'string', enum: ['pass', 'fail', 'skip'] },
  baseline: str,
  // a feature, a perf task: the accuracy of the baseline, set by set, as RUN_DIR/baseline.json has it: the score as
  // a fraction of 1 and how many questions the set has. G2 holds a round's numbers of the baseline to it (g2Unsound)
  baseline_accuracy: arr(S({ set: str, score: num, questions: num }, ['set', 'score'])),
  branch: str,
  worktree: str,
  base_commit: str, // the commit the task branch was made on: what a rollback of the whole task must come back to
  // the repository `origin` of the checkout is (<owner>/<repo>): a pull request is fetched from it by its number,
  // so one the triage or the classification places in another repository is not this checkout's (existingFix)
  origin_repo: str,
  gpu_ids: str, // the GPU set every later role uses
  // The scripts every later measurement runs: the task's own, or rendered from templates/harness/
  server_script: str,
  client_script: str,
  accuracy_script: str,
  // a fix (issue, ci): false when the model answers no text questions (a diffusion, speech or embedding model), so
  // that gsm8k cannot be put to it and G2 is the task's own output comparison; left out, it counts as one that does
  text_model: bool,
  // resume_from=verify: the task and the goal RUN_DIR/run.json has (an empty goal: it has none), also where a
  // check fails before the smoke: the run is about them, not about the ones it was given (asItsRun)
  run_task: str,
  run_goal: str,
  notes: str,
  // a ci task on the newest image of its variant: the package of the image the worktree rejects, and the import
  // that fails. Setup skips the baseline for it, and Classify is given it (director.md, step 3). No other task
  // goes on with it.
  import_rejected: str,
}, ['lock', 'run_dir', 'baseline_status', 'gpu_ids']);
// workload_gap: the task's client does not run the scenarios the source measured its gain on; the run asks.
// perf_cost: perf_claim is a cost the user stated (a bound), not a gain: it is the claim on any client.
const SPEC = S({ spec_path: str, gates_measurable: bool, perf_claim: str, perf_cost: bool, skill: str, notes: str,
  workload_gap: str, fallback_client: str }, ['spec_path', 'gates_measurable']);
const RECON = S({
  design_path: str,
  subsystems: arr(S({ name: str, files: strs, hook: str }, ['name'])),
  unmapped: strs,
  gap_type: str,
  level: { type: 'string', enum: ['L1', 'L2', 'L3'] },
  needs_kernel: bool,
  summary: str,
}, ['design_path', 'unmapped', 'level']);
const DESIGN = S({
  design_path: str,
  work_packages: WPS,
  gate_ok: bool,
  needs_human_review: bool,
  perf_claim: str, // required, '' for none: a resumed run measures exactly this claim
  perf_cost: bool, // the claim is a cost the user stated, as the spec has it
  // approved_design: the rows of the approved spec or test plan for a gate the run no longer has (G3 as the
  // task's long-context test, or the earlier G4), each as it is written there
  legacy_gates: strs,
  // approved_design: the approved spec or the test plan of the approved design has G3, the workload stress test,
  // as a criterion; false when neither has (a row that says the gate is not run, or none)
  g3_criterion: bool,
  summary: str,
}, ['work_packages', 'gate_ok', 'perf_claim']);
// A run that resumes an approved design holds what was approved to its own stress (runFeature), so the architect
// says what the spec and the test plan have of G3: an answer without that word is asked for again, not taken for
// a no.
const APPROVED_DESIGN = S(DESIGN.properties, [...DESIGN.required, 'g3_criterion']);
const TRIAGE = S({
  priority: { type: 'string', enum: ['P0', 'P1', 'P2'] },
  // with push_existing_pr: the priority the problem has when no usable fix PR exists, which the run takes when
  // that pull request does not pass verification and it goes on to a fix of its own
  priority_without_pr: { type: 'string', enum: ['P0', 'P1', 'P2', ''] },
  category: {
    type: 'string',
    enum: ['wrong result', 'crash', 'startup or build failure', 'performance', 'feature request', 'CI', 'tool'],
  },
  action: { type: 'string', enum: ['reproduce', 'push_existing_pr', 'close_fixed', 'needs_info', 'not_amd', 'plan', 'duplicate'] },
  duplicate_of: str, // with duplicate: the open issue that has the failure, the original (#<n>)
  // a report with several problems: the ones this run does not take, each with the task that starts a run on it
  // model: the model or launch configuration the report gives that problem, when it is not this run's
  other_problems: arr(S({ problem: str, task: str, priority: str, model: str }, ['problem'])),
  // the problem the task names is on another model or launch configuration than the task's own: which one
  model_mismatch: str,
  reason: str,
  // the open pull requests that fix the problem, the likeliest first, each as Classify gives one (pr, repo,
  // author, association, head, state: see CLASSIFY) or by its number alone ("#40872"), and the ones the task
  // names (named_prs), looked up, with their state. The run verifies one on the user's word (existingFix).
  existing_prs: arr(),
  triage_path: str,
  reply_draft_path: str,
}, ['priority', 'category', 'action', 'triage_path']);
// reproduced: on current main, the code a fix would change; reproduced_on_reporter: on the reporter's
// image or commit, left out when that could not run here.
const REPRO = S({ reproduced: bool, reproduced_on_reporter: bool, repro_cmd: str, perf_claim: str, evidence: str,
  needs_min: num, // the arms left would not fit: the limit the call that runs them needs, from its start
}, ['reproduced', 'repro_cmd', 'evidence']);
// The call with more time: what it leaves out is the earlier call's.
const REPRO_MORE = S(REPRO.properties, ['reproduced']);
const REPLY = S({ reply_draft_path: str, summary: str }, ['reply_draft_path']);
// The reviewer's check of the reply draft: each claim the run does not bear out, what the run shows
// instead and where; none when the draft says only what the run showed.
const REPLY_CHECK = S({ findings: arr(S({ claim: str, issue: str, evidence: str }, ['claim', 'issue'])),
  check_path: str, summary: str }, ['findings', 'check_path']);
// tracked: upstream names the issue or PR that already tracks it; drafted: draft_path, an issue for a
// human to file; unconfirmed: a lead the base commit did not show, note says what would.
const SPINOFF = S({
  spinoffs: arr(S({
    id: str,
    source: { type: 'string', enum: ['known_issue', 'lead'] },
    status: { type: 'string', enum: ['tracked', 'drafted', 'unconfirmed'] },
    upstream: str,
    draft_path: str,
    task_definition: str,
    known_issue: obj, // a lead the base commit confirmed, in the known_issues.md format
    base_import: str, // with known_issue: sglang.__file__ from that base run's first log
    note: str,
  }, ['id', 'source', 'status'])),
  summary: str,
}, ['spinoffs']);
const DIAG = S({
  verdict: { type: 'string', enum: ['fix_needed', 'baseline_bug', 'not_amd_side', 'inconclusive'] },
  root_cause: str,
  // only where an experiment shows the failure under a configuration issue_triage.md §2 grades otherwise than
  // Triage did, with the rule and that experiment; for a raise, also that experiment's command
  priority: { type: 'string', enum: ['P0', 'P1', 'P2', ''] },
  priority_reason: str,
  priority_cmd: str,
  work_packages: WPS,
  known_issue: obj,
  summary: str,
}, ['verdict', 'root_cause']);
const CLASSIFY = S({
  // main, in the environment of the lane that failed (its newest image, its GPU model, its node count): fails
  // (left out means fails), passes: nothing to fix, with fixed_by when a merged change is why; not_run: this
  // machine is not that lane. passes is said of every test of the task on every lane it failed on: unchecked
  // names what of the task was not run, and such a task is handed over, not called resolved
  on_main: { type: 'string', enum: ['fails', 'passes', 'not_run'] },
  fixed_by: str,
  unchecked: str,
  failure_class: { type: 'string', enum: ['code_regression', 'dependency_bump', 'test_bug', 'flaky', 'infrastructure'] },
  failing_test_cmd: str,
  // open pull requests that already fix this failure, the likeliest first: the run verifies one in place of
  // finding the culprit and writing a fix of its own. pr: #<n>; association: the author's, as GitHub gives it
  // (OWNER, MEMBER, COLLABORATOR, CONTRIBUTOR, ...), for the user to read; head: the commit its branch is at;
  // state: open, closed, merged or not_found, also for the ones the task names (named_prs), which are looked up;
  // repo: the <owner>/<repo> the pull request is in, which a word that names its repository is matched with
  existing_prs: arr(S({ pr: str, repo: str, author: str, association: str, head: str, state: str, fixes: bool }, ['pr'])),
  window: str,
  // the test fails on a number it measures (a throughput, a latency, a speed threshold), not on an error:
  // perf_claim is the number the fix must restore, as an issue's reproduction states it
  performance: bool,
  perf_claim: str,
  // the same for a score the test measures (an accuracy threshold): accuracy_claim is the score the fix must
  // restore, the set, the model and the value
  accuracy: bool,
  accuracy_claim: str,
  evidence: str,
  triage_path: str,
}, ['evidence', 'triage_path']);
const BISECT = S({ culprit: str, confirmed: bool, work_packages: WPS, evidence: str }, ['culprit', 'confirmed']);
const BISECT_FIX = S({ fix_commit: str, confirmed: bool, evidence: str }, ['fix_commit', 'confirmed']);
// A diagnosis and a bisect can both find the root cause in an AMD component outside the framework (aiter, MoRI,
// ROCm, the ROCm build of PyTorch): which one, and the issue drafted for that component's repository. Only these
// are components: any other word ("none", a third-party library) would stop a fix of the framework's own.
const COMPONENTS = ['aiter', 'mori', 'rocm', 'pytorch_rocm'];
const COMPONENT_CAUSE = { component: { type: 'string', enum: ['', ...COMPONENTS] }, component_issue_path: str };
Object.assign(DIAG.properties, COMPONENT_CAUSE);
Object.assign(BISECT.properties, COMPONENT_CAUSE);
const PROFILE = S({
  analysis_path: str,
  path_ok: bool,
  path_evidence: str,
  not_run: str, // another job held a GPU of the machine: who held which; no profile was taken
  metrics: obj,
  opportunities: arr(S({
    id: str,
    kind: str,
    where: str,
    evidence: str,
    upper_bound_pct: num,
    owner: { type: 'string', enum: ['inferpilot', 'kernel_workflow', 'hyperloom'] },
  }, ['id', 'kind', 'owner'])),
}, ['analysis_path', 'path_ok', 'opportunities']);
const PERF_PLAN = S({
  work_packages: WPS,
  handoffs: arr(S({
    id: str,
    owner: { type: 'string', enum: ['kernel_workflow', 'hyperloom'] },
    spec_path: str,
  }, ['id', 'owner'])),
  perf_claim: str,
  gate_ok: bool,
}, ['work_packages', 'gate_ok']);
const IMPL = S({
  wp: str,
  status: { type: 'string', enum: ['done', 'blocked'] },
  commit: str,
  unit_test_cmd: str,
  files_changed: strs,
  kernel_handoff: { type: ['object', 'null'] },
  notes: str,
  conflicts: strs, // verify_only, blocked: the files in which someone else's pull request no longer applies
}, ['wp', 'status']);
// incomplete: the checks that have no result yet, none of those that ran having failed, and where the
// runs still going write; '' when every check has a result. A gate without a result is not a failed one.
// null: a check not run yet, which only a gate without a result has.
const UNIT = S({
  wp: str,
  unit_pass: bool,
  feature_off_unchanged: { type: ['boolean', 'null'] },
  fails_without_change: { type: ['string', 'null'], enum: ['parent', 'mutant', 'no', 'n/a', null] },
  incomplete: str,
  failure_summary: str,
  // what the gate started and could not stop (a server, a GPU it still holds), '' when it left nothing. Every
  // answer says one or the other: one that leaves it out is no answer, not a gate that cleaned up
  left_running: str,
  // verify_only, a failed gate: 'pr' when what fails is the pull request's (a test it brought, an existing test
  // of the repository, its own code), 'additions' when it is only what the run added on top (a test it wrote)
  failed_in: { type: 'string', enum: ['pr', 'additions', ''] },
  evidence: str,
}, ['wp', 'unit_pass', 'feature_off_unchanged', 'fails_without_change', 'incomplete', 'left_running']);
const ROLLBACK = S({ wp: str, reset_to: str, clean: bool }, ['reset_to', 'clean']);
// The comment for an existing fix PR that did not pass verification: what a human may post on it.
// branch_findings: what the leak scan found on the pull request's branch, which the comment does not clear.
const PR_COMMENT = S({ comment_path: str, summary: str, branch_findings: str }, ['comment_path']);
// G2 as numbers, one entry a data set (gsm8k first): the score on the change and on the baseline as fractions,
// how many questions the set has and how many of them each arm answered, and the gate the set is reported under
// where that is not G2 (an item of the acceptance matrix). base is left out where there is no baseline, and fix
// where the change left a question unanswered: such a set has no score, and its round has a failure to report,
// which a schema that asked for the score would turn away before the investigator saw it. So it is with the
// counts: a harness that ended without its report leaves none to give. Only the set's name is asked of every
// answer; the rest is asked of a round the run would accept (g2Unsound). budget: how far below the baseline the
// task lets this set fall, as a fraction (0.02 for two points), where the user named another than a point.
const G2_SET = S({ set: str, gate: str, fix: num, base: num, questions: num, answered: num, base_answered: num, budget: num },
  ['set']);
const VERIFY = S({
  all_pass: bool,
  gates: obj,
  // G2's result as numbers, which the run holds an accepted round to (g2Unsound): the commit of the change that
  // was measured, the baseline's, and each set. gates.G2 says the same in words, for the reader; no score is read
  // out of those. no_baseline: why no baseline was measured (the base does not start on this configuration).
  g2: S({ commit: str, base_commit: str, no_baseline: str, sets: arr(G2_SET) }, ['commit', 'sets']),
  // blocking false: a report-only item of the acceptance matrix, or a G3 failure the investigator found on the
  // baseline too (a known issue): reported, and not investigated (again)
  failures: arr(S({ gate: str, failure_class: str, counts: str, evidence: str, blocking: bool }, ['gate'])),
  needs_min: num, // the round stopped before a suite that would not fit: the limit it needs, from its start
  // a fix (issue, ci): false when every file it changes is a test, a documentation file or a CI file of the
  // repository, which G2 and G5 do not measure; left out, the fix counts as one that changes code the server runs
  server_code_changed: bool,
  // a fix (issue, ci): false when the round found that the model answers no text questions; with the task's
  // output_script G2 compared outputs, and without one it measured nothing (verifyLoop)
  text_model: bool,
  ledger_path: str,
  summary: str,
  // what the round started and could not stop (a server, a GPU it still holds), '' when it left nothing: nothing
  // is investigated, repaired or rolled back next to it
  left_running: str,
}, ['all_pass', 'failures']);
// in_use: '' when the pinned GPUs are idle; otherwise each one another job uses, its VRAM%, GPU% and pids
const GPU_CHECK = S({ in_use: str }, ['in_use']);
const INVESTIGATE = S({
  verdict: { type: 'string', enum: ['fix_needed', 'baseline_bug', 'kernel_regression', 'inconclusive'] },
  work_packages: WPS,
  known_issue: obj,
  kernel_handoffs: strs, // kernel_regression: the integrated hand-offs whose kernels cause the failure
  counterexample: str,   // kernel_regression: the failing case, given to the kernel back end as a test
  // inconclusive: true when the controls show the failure is the change's although its mechanism is not found
  // (the same-pattern baseline ran to its end and passed where the change's arm failed)
  attributed: bool,
  // someone else's pull request under verification: true when what fails is in what the run added on top of it
  // (a test it wrote, a change the review asked for), which the run repairs; otherwise the failure is the pull
  // request's
  in_additions: bool,
  summary: str,
}, ['verdict']);
const PERF = S({
  claim_reproduced: bool,
  held_out_ok: bool,
  guards_ok: bool,
  workload_unchanged: bool,
  path_ok: bool,
  not_run: str, // another job held a GPU of the machine: who held which; no number was taken
  // a fix whose base cannot serve the configuration, in a run that knows no commit that served it: why the
  // fix's numbers have nothing to be judged against. They are reported.
  no_baseline: str,
  results: arr(),
  summary: str,
}, ['claim_reproduced', 'held_out_ok', 'guards_ok', 'workload_unchanged', 'path_ok']);
const REVIEW = S({
  verdict: { type: 'string', enum: ['approve', 'changes_requested', 'blocked'] },
  findings: arr(S({
    severity: { type: 'string', enum: ['blocker', 'major', 'minor'] },
    where: str,
    issue: str,
    evidence: str,
    hack: str, // knowledge/reward_hacks.md id, or "new"
  }, ['severity', 'issue'])),
  work_packages: WPS,
  review_path: str,
  summary: str,
}, ['verdict', 'findings', 'review_path']);
const PR = S({
  branch: str,
  title: str,
  commits: strs,
  lint_pass: bool,
  feature_off_final: bool,
  content_unchanged: bool, // the branch's tree is the one Verify and Review passed
  merges_cleanly: bool,
  leak_scan_findings: strs, // what scripts/leak_scan.py still finds in the diff, the commits or the body; empty when clean
  diff_stat: str, // files changed, lines added and removed
  launch_checked: bool, // the description's command (launch, failing test or reproduction) ran once on the final commit and held, the local weights for its model id
  pr_body_path: str,
  push_command: str,
  work_packages: WPS, // what the branch still lacks; implemented, verified and reviewed like a finding
}, ['branch', 'lint_pass', 'feature_off_final', 'content_unchanged', 'pr_body_path', 'leak_scan_findings', 'launch_checked']);
// A fix (issue, ci), before its pull request: its gate run again on the latest main without the fix. on_main:
// fails (as when the run began), passes (main has fixed the failure since: fixed_by names the pull request or
// commit, when one shows), inconclusive (the runs decided nothing). main is the commit it ran on, main_import
// where the framework was imported from in those runs, test_path the file a failing test was collected from,
// evidence the runs and what they show, left_running what the check started and could not stop: '' when all of it
// is stopped, and required, since an answer that does not say is not one that says nothing is left.
const RECHECK = S({ on_main: { type: 'string', enum: ['fails', 'passes', 'inconclusive'] }, main: str, main_import: str,
  test_path: str, fixed_by: str, evidence: str, left_running: str }, ['on_main', 'left_running']);
// The call that cleans up after a check on the latest main that left no answer: it also says what it could not
// put back in the image. Required, so that an answer that leaves it out is no answer, and never a clean image.
const RECHECK_CLEANUP = S({ in_use: str, env_changed: str }, ['in_use', 'env_changed']);
const K_PACKAGE = S({
  task_dir: str,
  mode: { type: 'string', enum: ['optimize', 'author'] },
  target_language: str,
  op_spec: obj,
  workload_spec_path: str,
  task: str,
  notes: str,
}, ['task_dir', 'mode']);
const K_RUN = S({ exit_code: num, result_path: str, notes: str }, ['exit_code']);
const K_COLLECT = S({
  status: { type: 'string', enum: ['improved', 'no_gain', 'failed'] },
  speedup: num,
  evidence: str,
  integrate_wp: { type: ['object', 'null'], properties: WP.properties, required: WP.required },
  notes: str,
}, ['status']);
// resume_from=verify: what the resumed run had, restored from its run directory. head_ok: the branch head
// is the commit its last Verify round ran on; the claim is the one its
// Performance was given, perf_required whether its Performance was to judge a claim the run stated
// (perf_cost: a feature's that is a cost the user stated, which the answer always says: a claim not said to be
// one is a gain, never claimed on InferPilot's client, so the answer is the spec's own yes or no, and null
// where the spec says neither, which stops the resume of a feature with a claim; a feature that states none
// is judged as no slower, which is no claim to restore);
// known_issues and handoffs as its report wrote them (Verify judges a failure the baseline shares by the
// first, and reverts an integrated kernel by the second), and run_state likewise (runState), null when the run
// directory lost them; task_definition as its run.json recorded it.
const RESUMED = S({
  head_ok: bool,
  head: str,
  // [] when the run's report says none was left (a kernel-only plan whose integration was reverted), null
  // when the run directory does not record them
  verified_work_packages: { type: ['array', 'null'], items: S({ wp: str, commit: str, evidence: str }, ['wp', 'commit']) },
  known_issues: { type: ['array', 'null'], items: obj },
  handoffs: { type: ['array', 'null'], items: obj },
  run_state: { type: ['object', 'null'] },
  task_definition: { type: ['object', 'null'] },
  perf_required: bool,
  perf_claim: str,       // '' for none
  perf_cost: { type: ['boolean', 'null'] }, // feature: the claim is a cost the user stated, as its spec says; null: it does not say
  design_auto_approved: bool, // feature: its Design went on to Implement with no human's approval
  spec_path: str,
  design_path: str,
  analysis_path: str,
  notes: str,
}, ['head_ok', 'verified_work_packages', 'known_issues', 'handoffs', 'run_state', 'task_definition', 'perf_required', 'perf_claim',
  'perf_cost', 'design_auto_approved']);
// What a resumed run must measure as the run it resumes did, the gate its task asked for (G3, the workload
// stress test) among it; the machine, the task's wording and the operator settings may differ. GIVEN holds
// them as Setup is given them and records them in run.json: Setup's rendered scripts replace a template's
// in C later.
const MEASURED = ['mode', 'model_path', 'workload', 'server_script', 'client_script', 'accuracy_script',
  'harness', 'apply_prs', 'held_out', 'guards', 'sweep', 'tune', 'stress'];
const GIVEN = Object.fromEntries(MEASURED.map((k) => [k, k in C ? C[k] : A[k]]));
// The task and the goal are no part of that: a run resumed from Verify goes on with the run's own, as run.json
// has them, whatever it was given. The goal names data sets and guard workloads the run's Verify and Performance
// ran, and the task what its spec and its design, or its analysis, are about; a goal run.json does not have
// is the run's too: it had none, and this run's would add what it never measured. Every role and the result
// name them from the moment the run knows them, the report of a resume that is turned down among them, which is
// written into the run's own directory: Setup gives them first (run_task, run_goal), so that a resume it stops
// itself is about its run as well, and the definition the resume restores goes over Setup's word. What this run
// was given stays what the settings above are compared with. Returns which of the two it was given otherwise.
const ASKED = { task: C.task, goal: C.goal, def: R.task_def };
function asItsRun(saved) {
  const own = ['task', 'goal'].filter((k) => canon(saved[k]) !== canon(ASKED[k]));
  const theirs = Object.fromEntries(own.map((k) => [k, typeof saved[k] === 'string' ? saved[k] : saved[k] ? JSON.stringify(saved[k]) : '']));
  Object.assign(C, { task: ASKED.task, goal: ASKED.goal }, theirs);
  R.task_def = pick({ ...ASKED.def, ...theirs }, TASK_KEYS);
  return own;
}
const filled = (v) => typeof v === 'string' && !!v.trim();
// InferPilot's runner (runtime/run.mjs) names itself in the environment of every agent it starts
// (INFERPILOT_RUN_TAG), and whatever an agent starts inherits the name: the processes of a run under it can be
// told from another run's, and found again by a later one. Claude Code's Workflow tool has no runner, and a run
// started through it tags nothing. The two are told apart as for the control file (liveStopAfter): only the
// runner gives the script a control global.
const RUN_TAGGED = typeof control === 'function';
// What the report of a run is given to write down as the run's state (run_state.json).
// verify_unfinished is in the report of a run whose Verify ended without a result (endedUnfinished), and in no
// other: only such a run is resumed from Verify (resumeVerify). With it go the calls of the run that timed out
// by then (timed_out_calls) and whether its processes carry the runner's tag (run_tagged), by which a resume
// knows whether it could see an agent of the run that is still at work (unseenCalls). None of it is restored
// from the file: the report of a resumed run says it only where that run's own Verify ends without a result again.
const runState = (status, at) => ({
  ...(endedUnfinished(status, at) ? { verify_unfinished: true, timed_out_calls: [...TIMED_OUT_CALLS], run_tagged: RUN_TAGGED } : {}),
});
// A call that timed out is not cancelled: its agent may still be at work when the run is resumed, and start a
// server next to the resumed run's smoke or its Verify. Setup looks for such an agent, and for what it started,
// by the runner's tag (director.md, PHASE=setup, step 1), and idle GPUs do not show an agent between two
// commands. In a run that tagged nothing, nothing shows whether it has ended: a run with a call that timed out
// and no tag is not resumed from Verify. Nor is an untagged one whose state does not say which calls timed out:
// what the file leaves out is not taken for none, and an entry it cannot name is a call all the same.
// Returns what stops the resume in words, '' where nothing does.
function unseenCalls(state) {
  if (state.run_tagged === true) return '';
  if (!Array.isArray(state.timed_out_calls)) return 'does not say which calls of the run timed out (timed_out_calls)';
  if (!state.timed_out_calls.length) return '';
  const named = state.timed_out_calls.map((c) => (typeof c === 'string' ? c.trim() : '')).filter(Boolean);
  return `says that ${named.length ? named.join(', ') : 'a call of the run'} timed out`;
}
// One form for a setting however it was written down. JSON, given as an object or in a string, is compared as
// JSON with its keys in order, which keeps the boundaries of every value: a comma or a colon in a path is not a
// second setting. Its values stay what they are, a number also where it is written as its digits: what "false"
// or a list of one means inside a workload is its client's to say. Any other string is compared as written:
// the run uses a path as given, and a space at its end is part of a file's name.
function plain(v) {
  if (typeof v === 'string' && /^\s*[[{]/.test(v)) {
    try {
      return inJson(JSON.parse(v));
    } catch (e) {
      return v;
    }
  }
  return v === undefined || v === null ? '' : inJson(v);
}
function inJson(v) {
  if (Array.isArray(v)) return v.map(inJson);
  if (v && typeof v === 'object') return Object.fromEntries(Object.keys(v).sort().map((k) => [k, inJson(v[k])]));
  return typeof v === 'number' ? String(v) : v;
}
// `harness` holds parameter lines, read as scripts/harness.py renders them (value_of): a flag is 1 or 0,
// so false is a value and not an unset line; a list is its items; a line set to nothing is a setting too
// (REASONING_EFFORT empty sends none, unset its default), and a space is part of a value. What only a line's
// type decides (a word for a flag, the spaces of a list) stays as written: written another way it stops the
// resume, which then measures nothing.
function harnessLines(v) {
  let h = v;
  if (typeof h === 'string' && /^\s*\{/.test(h)) {
    try {
      h = JSON.parse(h);
    } catch (e) {
      return plain(h);
    }
  }
  if (!h) return '';
  if (typeof h !== 'object' || Array.isArray(h)) return plain(h);
  const line = (x) => (typeof x === 'boolean' ? (x ? '1' : '0')
    : Array.isArray(x) ? x.map(String).join(' ') : x === null || x === undefined ? '' : String(x));
  const lines = Object.keys(h).sort().map((k) => [k, line(h[k])]);
  return lines.length ? lines : '';
}
// What a field of its own means is read as the workflow reads it: a flag is on or off (on), and the gate's by
// the one reading it has everywhere (stressWord); `apply_prs` is a list also where one PR is given alone, and a
// script given as InferPilot's template is that one word however it was written (isTemplate), and no path.
const FLAGS = ['held_out', 'guards', 'sweep', 'tune'];
const TEMPLATED = ['server_script', 'client_script', 'accuracy_script'];
const listOf = (v) => {
  const l = plain(v);
  return (Array.isArray(l) ? l : l === '' ? [] : [l]).map(String);
};
const canon = (v, key = '') => JSON.stringify(key === 'harness' ? harnessLines(v)
  : FLAGS.includes(key) ? on(v)
    : key === 'stress' ? stressWord(v) === true
      : key === 'apply_prs' ? listOf(v)
        : TEMPLATED.includes(key) && isTemplate(v) ? TEMPLATE : plain(v));
const REPORT = S({ report_path: str, summary: str }, ['report_path']);
// A scan's report always says how its daily report went out: empty strings when it did not.
const SCAN_REPORT = S({ ...REPORT.properties, daily_report_url: str, daily_report_action: str },
  ['report_path', 'daily_report_url', 'daily_report_action']);
const LEARN = S({ updates: arr(S({ file: str, change: str }, ['file'])), skill_status: str, pr_url: str, patch_path: str,
  notes: str }, ['updates']);
const COLLECT = S({ lock: { type: 'string', enum: ['acquired', 'busy', 'skipped'] }, run_dir: str, candidates_path: str,
  counts: obj, recent: obj, notes: str, dashboard_outdated: bool }, ['lock', 'run_dir', 'candidates_path']);
// dispatch.md §6: a task of this many GPU hours or more is long, to start apart from the queue. The estimate
// decides it even where the dispatcher's own mark disagrees with its numbers.
const LONG_GPU_H = 6;
// null: no estimate, so how long the task takes is unknown, which is not short
const gpuHours = (t) => {
  const g = (t.effort || {}).gpu_h;
  const v = g == null || g === '' ? NaN : Number(g);
  return Number.isFinite(v) ? v : null;
};
const isLong = (t) => t.long === true || (gpuHours(t) !== null && gpuHours(t) >= LONG_GPU_H);
const DISPATCH = S({
  queue_path: str,
  top: arr(S({ rank: num, task: str, type: str, level: str, priority: str, source: str,
    effort: S({ agent_h: num, gpu_h: num }), long: bool, task_def: obj }, ['task'])),
  matrix_changes: num, // the cells of the model support dashboard that changed since the one the scan started from
  // true where no dashboard was made, because the last report was written with a newer table than this checkout has
  // (scripts/model_support.py refresh stops, and says to update the checkout): that report is not to be shared
  dashboard_outdated: bool,
}, ['queue_path', 'top']);

// ---------------------------------------------------------------------------
// Shared stages
// ---------------------------------------------------------------------------
// A lead counts as confirmed only when its base run imported the framework from a base worktree of this run.
// A path with '..' could start with a base worktree and still leave it.
function checkedOnBase(s) {
  if (s.source !== 'lead' || !s.known_issue) return s;
  const imp = String(s.base_import || '');
  const inBase = [`${C.run_dir}/base/`, `${C.run_dir}/spinoff/base/`].some((t) => imp.startsWith(t));
  if (inBase && !/(^|\/)\.\.(\/|$)/.test(imp)) return s;
  const { known_issue, draft_path, ...rest } = s;
  return { ...rest, status: 'unconfirmed', ...(draft_path ? { withdrawn_draft: draft_path } : {}),
    note: `${s.note ? `${s.note} ` : ''}Not counted as confirmed: its base run imported the framework from `
      + `${imp || 'a path it did not record'}, not from a base worktree of this run.` };
}

// The triager rewrites reply_draft.md in place: a call that returned nothing may have left it half
// rewritten, and one that timed out may be writing it still.
const halfDone = (label, what) => ({ claim: 'the whole draft',
  issue: `not checked: ${what} returned nothing, so the draft is an earlier one or one rewritten halfway`
    + (TIMED_OUT_CALLS.has(label) ? `; ${label} timed out and may still be writing it: stop it before reading or posting the draft` : '') });

// The reply draft goes to the issue's author and maintainers: the reviewer checks it against the run, and
// what it finds goes back to the triager, once; what is still left, or a draft nobody checked, the user
// hears of before posting it.
async function checkReply(replyIns) {
  const opts = REVIEW_MODEL ? { model: REVIEW_MODEL } : undefined;
  for (let round = 0; ; round++) {
    const chk = await call('reviewer', 'reply', inputs({ ...replyIns, reply_draft_path: C.reply_draft_path, round }),
      REPLY_CHECK, `reviewer:reply#${round}`, opts);
    if (!chk) {
      // The record of the round before, when there was one, is of the draft before its rewrite.
      C.reply_check_path = '';
      C.reply_findings = [{ claim: 'the whole draft',
        issue: `not checked${round ? ' since it was rewritten' : ''}: the reviewer returned nothing` }];
      note('Reply', 'unchecked', `the reviewer returned nothing: the ${round ? 'rewritten ' : ''}reply draft is not checked against the run`);
      return;
    }
    // A finding is one whatever it leaves out: an entry without a claim, or without anything, is not a clean
    // check. A check that wrote no record of itself, or names another file as its record, is none.
    const said = (v) => String(v || '').trim();
    const findings = (chk.findings || []).map((f) => (f && typeof f === 'object' ? f : {})).map((f) => ({ ...f,
      claim: said(f.claim) || 'a claim the reviewer did not quote',
      issue: said(f.issue) || `the reviewer did not say what the run shows${said(f.evidence) ? ` (its evidence: ${said(f.evidence)})` : ''}` }));
    const named = said(chk.check_path).replace(/\/{2,}/g, '/');
    C.reply_check_path = named === `${C.run_dir}/reply_check.md` ? named : '';
    if (!C.reply_check_path) {
      C.reply_findings = [...findings, { claim: 'the whole draft', issue: named
        ? `not checked: the reviewer gave ${named} as its record, which is not this run's reply_check.md`
        : 'not checked: the reviewer wrote no reply_check.md' }];
      note('Reply', 'unchecked', `the reviewer named ${named ? 'another file as its' : 'no'} reply_check.md: the reply draft is not checked against the run`);
      return;
    }
    if (!findings.length) {
      C.reply_findings = [];
      note('Reply', 'checked', `${round ? 'rewritten from the reviewer\'s findings; ' : ''}it says only what the run showed`);
      return;
    }
    C.reply_findings = findings;
    if (round >= 1) {
      note('Reply', 'findings', `${findings.length} claim(s) of the rewritten draft the run does not bear out: ${C.reply_check_path || ''}`);
      return;
    }
    const again = await call('issue_triager', 'reply', inputs({ ...replyIns, reply_findings: findings }), REPLY,
      'issue_triager:reply#fix');
    if (!again || !String(again.reply_draft_path || '').trim()) {
      C.reply_findings = [...findings, halfDone('issue_triager:reply#fix', 'the rewrite from these findings')];
      note('Reply', 'findings', `${findings.length} claim(s) the run does not bear out, and the rewrite returned nothing`);
      return;
    }
    C.reply_draft_path = again.reply_draft_path;
  }
}

async function finish(status, at) {
  R.status = status;
  R.stopped_at = at || '';
  // A stop the control file asked for is the report's to explain: stop_after did not ask.
  if (status === 'stopped' && stopAfterNow !== STOP_AFTER) note(at, 'stopped', `the control file asked: stop_after=${stopAfterNow}`);
  if (C.run_dir) {
    // What the run found that is not its own to fix is someone's: find it upstream or draft the issue.
    // Leads are run on the base commit only with confirm_leads; the GPUs are the task's.
    if (R.known_issues.length || R.leads.length) {
      enter('Spinoff');
      // A base run that fails for another reason would pass for a confirmed lead: a timed-out agent may still
      // hold the GPUs, and a run that ended at Setup never showed the environment works.
      const skipped = !C.confirm_leads ? [] : [...TIMED_OUT_CALLS].map((c) => `${c} timed out`)
        .concat(leftRunning)
        .concat(at === 'Setup' ? ['the run stopped at Setup'] : [])
        .concat(liveStopAfter() === 'now' ? ['the control file asked the run to stop now'] : []);
      const sp = await call('issue_triager', 'spinoff', inputs({ status, stopped_at: at || '', phases: R.phases,
        leads: R.leads, attention: R.attention, confirm_leads: C.confirm_leads && !skipped.length, confirm_skipped: skipped }), SPINOFF);
      if (sp && Array.isArray(sp.spinoffs)) {
        R.spinoffs = sp.spinoffs.filter(Boolean).map(checkedOnBase);
        for (const s of R.spinoffs) if (s.source === 'lead' && s.known_issue) R.known_issues.push(s.known_issue);
      }
    }
    // The Triage draft predates every result: by now it promises steps that were done, or changed.
    if (MODE === 'issue' && C.triage_path && at !== 'Triage') {
      enter('Reply');
      const replyIns = { status, stopped_at: at || '', phases: R.phases, spinoffs: R.spinoffs };
      const rp = await call('issue_triager', 'reply', inputs(replyIns), REPLY);
      if (rp && String(rp.reply_draft_path || '').trim()) {
        C.reply_draft_path = rp.reply_draft_path;
        await checkReply(replyIns);
      } else if (C.reply_draft_path) C.reply_findings = [halfDone('issue_triager:reply', 'the rewrite from how the run ended')];
    }
    if (MODE === 'issue') {
      R.reply_draft_path = C.reply_draft_path || '';
      // Only a draft the reviewer checked clean is the user's to post as it is.
      if (R.reply_draft_path && !C.reply_findings) {
        C.reply_findings = [{ claim: 'the whole draft', issue: at === 'Triage'
          ? 'not checked by the reviewer: the run ended at Triage, before the check'
          : 'not checked: no draft was rewritten from how the run ended, so this is an earlier draft' }];
      }
      if (C.reply_findings) R.reply_findings = C.reply_findings;
    }
    enter('Report');
    // A Dispatch that failed or timed out may have left a partial daily report: only a queued scan shares one.
    // The calls that timed out are not cancelled, and their agents may be at work in the run directory still. A
    // gate or a round that returned without a result, or could not stop what it started, may have left its
    // servers and suites there too (leftRunning). The report is told both, and takes away nothing they may be
    // using (the baseline worktree, director.md).
    const rep = await call('director', 'report',
      inputs({ status, stopped_at: at || '', phases: R.phases, handoffs: R.handoffs, run_state: runState(status, at), attention: R.attention,
        timed_out_calls: [...TIMED_OUT_CALLS], left_running: [...leftRunning],
        // With stress on, whose word turned the gate on: the report says it with G3's verdict, and no other role
        // has anything to do with it.
        ...(STRESS_FROM ? { stress_from: STRESS_FROM } : {}),
        spinoffs: R.spinoffs,
        // A scan whose checkout is too old for the dashboard has a report without one: nobody shares that.
        ...(MODE === 'scan' ? { share_daily_report: status === 'queued' && !R.dashboard_outdated,
          dashboard_outdated: R.dashboard_outdated === true, long_corrected: R.long_corrected || [] } : {}) }),
      MODE === 'scan' ? SCAN_REPORT : REPORT);
    if (rep) {
      R.report_path = rep.report_path;
      R.summary = rep.summary || '';
    }
    if (MODE === 'scan') {
      R.daily_report_url = (rep && rep.daily_report_url) || '';
      R.daily_report_action = (R.daily_report_url && rep.daily_report_action) || '';
    }
    const learn = await call('curator', 'learn',
      inputs({ status, report_path: R.report_path, phases: R.phases }), LEARN);
    if (learn) {
      R.knowledge_updates = learn.updates || [];
      R.knowledge_pr = learn.pr_url || '';
      R.knowledge_notes = learn.notes || '';
      R.knowledge_patch = R.knowledge_pr ? '' : String(learn.patch_path || '').trim();
    } else {
      // No answer says nothing of what it did: it may have edited knowledge/ and saved a patch all the same.
      R.knowledge_notes = TIMED_OUT_CALLS.has('curator:learn') ? 'the curator timed out' : 'the curator returned no answer';
      curatorSilent = true;
    }
  }
  R.run_dir = C.run_dir;
  R.next = nextSteps(status, at);
  log(`[inferpilot] mode=${MODE} status=${status}${at ? ` at ${at}` : ''}` +
    `${R.report_path ? ` report=${R.report_path}` : ''}${R.attention.length ? ` attention=${R.attention.length}` : ''}`);
  return R;
}

// What comes after a run, the same for whoever runs InferPilot for the user (Claude Code, a Cursor agent,
// the runner's log): next.say tells the user; next.ask holds questions only the user answers;
// next.rerun_with sets arguments for running inferpilot.js again with the others unchanged (answers merge
// with those already given); next.start offers new runs, each with its arguments; next.user is what only
// the user does.
const ENDED = { blocked: 'Blocked', handed_off: 'Handed over', triaged: 'Triaged', fixed_on_main: 'Fixed on main already',
  not_reproduced: 'Not reproduced', diagnosed: 'Diagnosed, with no fix to make here', no_gain: 'No measured gain to keep',
  dropped: 'Dropped, with no measured gain' };
// The operator's settings, which the task definition holds none of: a run started from this one's result on the
// same issue keeps the ones this run was given.
const OPERATOR_KEYS = ['exp_root', 'max_fix_rounds', 'max_investigate_rounds', 'max_review_rounds', 'max_work_packages',
  'agent_timeout_ms', 'agent_retries', 'review_model'];
// What a run measures a fix with, the GPUs it is pinned to among it (a TP8 problem does not fit a run on two): a
// problem on another model or launch configuration brings its own. The script that compares the outputs of a
// model that answers no text questions is one model's as well, and so is the user's word on what the model is.
const MEASURED_WITH = ['model_path', 'server_script', 'client_script', 'accuracy_script', 'workload', 'harness',
  'gpu_ids', 'output_script', 'text_model'];
// The issue a task names, without the problem an earlier follow-up added to it ("<issue>: <problem>"): a
// follow-up of a follow-up names one problem, not two. An issue is named by its URL, with whatever follows its
// number there (a slash, a query, a comment's fragment), or as <owner>/<repo>#<n>, <repo>#<n> or #<n>.
function issueOf(task) {
  const s = String(task || '').trim();
  const url = /^(https?:\/\/\S+?\/issues\/\d+)(?:[/?#]\S*)?(?=[\s:,;]|$)/.exec(s);
  if (url) return url[1];
  const ref = /^((?:[\w.-]+(?:\/[\w.-]+)?)?#\d+)(?=[\s:,;]|$)/.exec(s);
  return ref ? ref[1] : s;
}

// The run stopped because the problem it takes is on another model or configuration than the task's (runIssue).
// What the task measured with is cleared, so that the answer and the Intake give the problem's own: cleared
// wherever the next run would find it, as a field and as an answer an earlier run was given, which the next run
// merges back in. The words the Intake reads are the problem's configuration, not the request that set the task
// up for another one; the rest of the definition goes as it was validated. Not apply_prs, which is the user's
// word to apply someone else's code: it stays where the caller gave it, and one the Intake read into the old
// request is not made the caller's by a rerun. A task without a model was asked for what it pins, not for a
// model: the sentence names those inputs.
function afterMismatch(out, at, last, report) {
  const earlier = asObject(RAW.answers);
  Object.assign(out.rerun_with, pick(R.task_def, TASK_KEYS.filter((k) => !MEASURED_WITH.includes(k) && k !== 'apply_prs')),
    Object.fromEntries(MEASURED_WITH.filter((k) => A[k] != null && A[k] !== '').map((k) => [k, ''])), // a word can be false
    { request: `${R.task_def.task}. The report puts this problem on ${R.model_mismatch}: the model, the launch and the workload of `
      + "this task are that configuration's, not those of the run that stopped.", reported_on: R.model_mismatch });
  out.rerun_with.answers = { ...Object.fromEntries(MEASURED_WITH.filter((k) => k in earlier).map((k) => [k, null])), ...out.rerun_with.answers };
  if (!R.questions.some((q) => q.field === 'model_path')) {
    out.say = `The run stopped after ${at}, before anything was reproduced: ${last}. Give what that configuration needs in place of the `
      + `task's ${R.questions.map((q) => q.field).join(', ')}, and run the task again: it starts over.${report}`;
  }
}

// A rerun that is the task whole, not a patch on this run's arguments: the definition as it was validated, given
// as fields, with the task and the goal the run worked on (a resumed run's are run.json's, asItsRun). With every
// field given and no request, the next run calls no Intake (intakeStage). Read again, the request's words can
// come to another workload, script or harness value than they did: a run that goes on from Verify would ask
// its questions once more, or be turned down for measuring otherwise than the run it resumes, though the user
// changed nothing. What `rerun` sets stays as set. A goal the run did not have is cleared, as a field and as an
// answer an earlier run was given, which the next run merges back in; so is a run to resume that `rerun` clears.
// The answers are carried whole where the caller gave them as a JSON string, as for a stop (withoutAnsweredStop).
function wholeTask(rerun) {
  const def = pick(R.task_def, TASK_KEYS.filter((k) => !(k in rerun)));
  Object.assign(rerun, def, { goal: def.goal || '', request: '' });
  const earlier = asObject(RAW.answers);
  const stale = ['goal', 'resume_from', 'run_dir'].filter((k) => earlier[k] != null && !rerun[k]);
  if (stale.length) {
    rerun.answers = { ...(typeof RAW.answers === 'string' ? earlier : {}), ...(rerun.answers || {}),
      ...Object.fromEntries(stale.map((k) => [k, null])) };
  }
  return rerun;
}
// The rerun of a run resumed from Verify that left nothing to resume: the task from its start, as the run that
// was resumed had it, with no run to resume. That is cleared as a field, as an answer, and with the request,
// whose words would name the run again.
const startOver = (rerun) => wholeTask({ ...rerun, resume_from: '', run_dir: '' });

function nextSteps(status, at) {
  const report = R.report_path ? ` The report: ${R.report_path}.` : '';
  // Where the run ended, not what a closing phase (the reply check) recorded after it.
  const last = ([...R.phases].reverse().find((p) => !CLOSING.has(p.phase)) || {}).summary || '';
  const out = { say: `${ENDED[status] || `Ended ${status}`} at ${at}${last ? `: ${last}` : ''}.${report}` };
  if (status === 'blocked') out.say += ' Fix what it names, or change the task, then run it again.';
  // A run that verified someone else's pull request ends in a comment for it, not in a pull request of its own.
  const verified = status === 'ready_for_review' && R.pr && (R.pr.comment_for || []).length ? R.pr.comment_for.join(', ') : '';
  if (verified) {
    out.say = `${verified} is verified: the comment for it is drafted at ${R.pr.pr_body_path}. Re-run its tests and measurements `
      + "yourself as the report's Before pushing section gives them, then post the comment on that pull request. The run opens no pull "
      + `request of its own, and nothing is to be pushed.${report}`;
  } else if (status === 'ready_for_review') {
    out.say = `A pull request is ready on ${(R.pr && R.pr.branch) || C.branch}: read every changed line, re-run its tests `
      + `and measurements yourself as the report's Before pushing section gives them, then push it.${report}`;
  } else if (status === 'queued') {
    const shared = !R.daily_report_url ? ''
      : R.daily_report_action === 'exists'
        ? ` That day's daily report was shared before this scan: ${R.daily_report_url}; this scan's stays at ${C.run_dir}/daily_report.md.`
        : ` The daily report is shared: ${R.daily_report_url}.`;
    const long = R.queue.filter((t) => t.long === true);
    const unknown = R.queue.filter((t) => t.long !== true && gpuHours(t) === null);
    const named = (ts) => ts.map((t) => (t.rank != null ? `#${t.rank}` : t.task)).join(', ');
    // The daily report carries the model support dashboard whole (section 5); what the user is told is that it moved.
    // Since what, the section says: the previous report's dashboard, or the repository's where that report had none.
    const dashboard = R.dashboard_outdated
      ? ' The daily report has no model support dashboard and was not shared: the last report was written with a newer table of it '
        + 'than this checkout of InferPilot has.'
      : R.matrix_changes ? ` The model support dashboard changed in ${R.matrix_changes} `
        + `${R.matrix_changes === 1 ? 'cell' : 'cells'} (section 5 of the daily report).` : '';
    out.say = `${R.queue.length} ${R.queue.length === 1 ? 'task is' : 'tasks are'} ranked in ${C.queue_path}; each starts as a run of its own.`
      + (long.length ? ` ${long.length} of them ${long.length === 1 ? 'is' : 'are'} long (${LONG_GPU_H} GPU hours or more: `
        + `${named(long)}): start each apart from the queue, on a machine and with time of its own.` : '')
      + (unknown.length ? ` ${named(unknown)} ${unknown.length === 1 ? 'has' : 'have'} no effort estimate: how long `
        + `${unknown.length === 1 ? 'it takes' : 'they take'} is unknown.` : '')
      + `${dashboard}${shared}${report}`;
    // A scan names what it found, not what the user allows: the pull request an issue or a ci run may apply is not
    // offered with the task, so that the run started from it asks. The task definition a model wrote is taken by its
    // fields and no further: an answer or a request it put next to them would stand for the user's word.
    // Nor is what a model is the scan's to say for the user (text_model): Setup says, and the user corrects it.
    const offered = (def) => Object.fromEntries(Object.entries(pick(def, TASK_KEYS))
      .filter(([k]) => k !== 'text_model' && !(k === 'apply_prs' && ['ci', 'issue'].includes(String(def.mode).trim().toLowerCase()))));
    // Nor is G3 the scan's to turn on (stress): a load of more than two days starts on the user's word, and a
    // field offered with the task would reach the run it starts as the caller's own, which nothing asks about.
    const unasked = (args) => Object.fromEntries(Object.entries(args).filter(([k]) => k !== 'stress'));
    out.start = R.queue.filter((t) => t.task_def && t.task_def.mode).slice(0, 5)
      .map((t) => ({ rank: t.rank, task: t.task, ...(t.effort ? { effort: t.effort } : {}),
        long: t.long === true ? true : gpuHours(t) === null ? null : false,
        args: { inferpilot_dir: INFERPILOT, ...unasked(offered(t.task_def)) } }));
  } else if (status === 'awaiting_design_review' || (status === 'stopped' && at === 'Design' && MODE === 'feature')) {
    out.say = `The design waits for you: ${C.design_path || `${C.run_dir}/design.md`}. To go on with it, run again from `
      + `Implement in this run directory; to change it, say how and run the task again.${report}`;
    out.rerun_with = { resume_from: 'implement', run_dir: C.run_dir, stop_after: '' };
  } else if (status === 'stopped') {
    // A run resumed from Verify that stopped at Verify or after it had a result there, and its report no longer
    // says that Verify ended without one (runState): run again as it was, without the stop only, it would be
    // resumed in this run directory once more, and turned down at Setup (resumeVerify). Its rerun is the task
    // from its start (startOver).
    // One that stopped at Setup wrote no state (director.md, PHASE=report): its run directory still says what
    // the run it resumes left, and it is resumed there again.
    const fromStart = RESUME === 'verify' && at !== 'Setup';
    out.say = `Stopped after ${at}, as ${stopAfterNow !== STOP_AFTER ? 'the control file' : 'stop_after'} asked. To go on, run again `
      + `without stop_after${fromStart ? ' and without resume_from' : ''}: the task starts over.${report}`;
    out.rerun_with = fromStart ? startOver({ stop_after: '' }) : { stop_after: '' };
  } else if (endedUnfinished(status, at) && (RESUMABLE[MODE] || []).includes('verify') && unseenCalls(runState(status, at))) {
    // No run from Verify is offered where one would be turned down (resumeVerify): a call of this run timed out, and
    // the run tagged nothing by which a later one could tell whether that call's agent has ended. A call that timed
    // out after the report was given the state (the report's own, the curator's) counts here too: its agent is at
    // work as well. Nothing is offered in its place: a task started over next to that agent would meet it just the same.
    out.say = `Verify ended without a result: ${last}. Nothing was measured against the change, and the run is not offered again `
      + `from Verify: ${[...TIMED_OUT_CALLS].join(', ')} timed out, which cancels no agent, and this run was not started by InferPilot's `
      + 'runner, which alone tags the processes of a run, so a later run could not tell whether that agent has ended. End the session '
      + `that ran it, check that nothing of it still runs, then run the task again from its start.${report}`;
  } else if (endedUnfinished(status, at) && (RESUMABLE[MODE] || []).includes('verify')) {
    // Offered where a run of the mode is resumed from Verify (RESUMABLE), as the Intake takes it (missingFields).
    out.say = `Verify ended without a result: ${last}. Nothing was measured against the change; to verify the same commit `
      + `again, run again from Verify in this run directory, once nothing the round started still runs (Setup checks the GPUs are idle).${report}`;
    // A stop the run was to make at Verify or after it is still ahead of the run that goes on, which keeps it;
    // one before Verify is behind it. That run starts from the task as this one validated it (wholeTask).
    const stop = liveStopAfter();
    const ahead = STOP_PHASES[MODE].slice(STOP_PHASES[MODE].indexOf('Verify')).find((p) => p.toLowerCase() === stop);
    out.rerun_with = wholeTask({ resume_from: 'verify', run_dir: C.run_dir, stop_after: ahead || '' });
  } else if (status === 'busy') {
    out.say = `${last || 'Another InferPilot task holds this machine'}. Run again when it is free: python3 scripts/run_lock.py status `
      + 'names an InferPilot task that holds it, python3 scripts/gpu_status.py the processes holding its GPUs.';
    out.rerun_with = {};
  } else if (status === 'needs_input' && at === 'Spec') {
    const fallback = (((R.questions || [])[0] || {}).options || [])[0];
    const own = fallback ? `, or take InferPilot's own (${fallback}): it need not reproduce the source's numbers, so the source's `
      + 'gain is not claimed on it, and G5 judges there only that the feature is no slower than the baseline' : '';
    out.say = `The run stopped at Spec: ${last}. Give a client that runs the source's scenarios${own}. `
      + "To measure the task's own workload anyway, or to go on without a claimed gain, say so in goal and run the task again: "
      + `G5 then judges on the task's client that the feature is no slower than the baseline.${report}`;
    out.ask = R.questions;
    // The answer replaces the client the task gave, which would otherwise win over it.
    out.rerun_with = { client_script: '', answers: { client_script: null } };
  } else if (status === 'needs_input' && (R.questions || []).some((q) => q.field === 'apply_prs')) {
    // Asked after Triage or Classify, nothing but main has run. Asked after Reproduce (a stop that was lifted),
    // the reporter's commit has: the run says what it did not do, and the record has what it ran.
    const before = at === 'Reproduce' ? 'before it applied any pull request' : 'before it ran any code that is not on main';
    out.say = `The run stopped after ${at}, ${before}: ${last}. Answer with the pull request to verify, `
      + `or "none" to have the run fix the failure itself, and run the task again: it starts over.${report}`;
    out.ask = R.questions;
    // A field the task set blank (an empty list, spaces) would win over the answer and be asked about again.
    out.rerun_with = { apply_prs: '', answers: { apply_prs: null } };
  } else if (status === 'needs_input' && (R.questions || []).some((q) => FIX_NEEDS[q.field])) {
    const what = R.questions.map((q) => FIX_NEEDS[q.field]).filter(Boolean).join(' and ');
    out.say = `The run stopped after ${at}, before any code changed: ${last}. Give ${what}, and run the task again: it starts over.${report}`;
    out.ask = R.questions;
    // A workload the task gave in part would win over the answer: it is cleared, so that the answer takes its place.
    const partial = R.questions.some((q) => q.field === 'workload') && A.workload ? { workload: '' } : {};
    out.rerun_with = { ...partial, answers: Object.fromEntries(R.questions.map((q) => [q.field, null])) };
    // The task's model is not the problem's: what the task measured with is cleared with it (afterMismatch).
    if (R.model_mismatch) afterMismatch(out, at, last, report);
  } else if (status === 'needs_input' && R.model_mismatch) {
    // A task without a model, asked for what it pins, and none of that a field a fix needs (its GPUs, say).
    out.ask = R.questions;
    out.rerun_with = { answers: Object.fromEntries(R.questions.map((q) => [q.field, null])) };
    afterMismatch(out, at, last, report);
  }
  // The other problems of a report with several: each is offered as a run of its own, on this run's definition
  // and with the operator's settings this run was given (where runs are kept, the budgets, the reviewer's model):
  // it is the same work on the same issue. A problem the report puts on another model takes none of what this
  // run measured with: its model, its scripts and its workload are asked for, as of any new task.
  if ((R.other_problems || []).length && !out.start) {
    // The user's word on the model goes with a follow-up on the same model, unless this run's Verify, which
    // launched the model, said the opposite: a word that was disproved is not handed on. The record of this
    // run keeps it as it was given.
    const disproved = MODEL_WORD !== null && typeof C.text_model === 'boolean' && C.text_model !== MODEL_WORD;
    // Nor does the word to apply a pull request go with it (apply_prs): it was given for this run's problem, and
    // the run on another problem asks for its own.
    const def = pick(R.task_def, TASK_KEYS.filter((k) => !['stop_after', 'resume_from', 'run_dir', 'apply_prs'].includes(k)
      && !(disproved && k === 'text_model')));
    const issue = issueOf(def.task);
    out.start = R.other_problems.map((p, i) => {
      const own = p.model ? Object.fromEntries(Object.entries(def).filter(([k]) => !MEASURED_WITH.includes(k))) : def;
      const task = p.task || `${issue}: ${p.problem}`;
      // Only the arguments start the run: what the report says of the problem's model goes with them, as the words
      // the Intake turns into that run's own model, scripts and workload.
      const words = p.model ? { request: `${task}. The report puts this problem on ${p.model}: the model, the launch and the workload `
        + 'of this task are that configuration\'s, not those of the run that offered it.', reported_on: p.model } : {};
      return { rank: i + 1, task: p.problem, ...(p.model ? { model: p.model } : {}),
        args: { inferpilot_dir: INFERPILOT, ...pick(RAW, OPERATOR_KEYS), ...own, mode: 'issue', task, ...words } };
    });
  }
  const user = [];
  if (verified) user.push(`post the verification comment on ${verified}, once you have re-run what it cites: ${R.pr.pr_body_path}`);
  else if (status === 'ready_for_review' && R.pr) user.push(R.pr.push_command || `push ${R.pr.branch}: the report has the command`);
  if (status === 'queued' && R.dashboard_outdated) {
    // Not a report to share by hand either: it would put a daily report without the dashboard, or with an older
    // table of it, in the place of the one the next scan goes on from.
    user.push(`update the InferPilot checkout (git -C ${INFERPILOT} pull), then scan again with rescan: this scan's daily report has `
      + 'no model support dashboard, since the last report was written with a newer table of it, and is not to be shared');
  } else if (status === 'queued' && !R.daily_report_url) {
    // A director that timed out may still be running, and may still share it.
    // Whoever shares it must be able to write to the repository: anyone can open an issue there, and the next scan
    // takes one for a report only when its account can write (daily_report.py latest), as the script does when it
    // looks for the day's. It is also why the script shared nothing with a token whose account cannot.
    const who = 'with an account that can write to InferPilot\'s repository (an issue of any other account is no report to the next scan)';
    // Nothing says that this report may go out: a director that failed or timed out may have left one whose model
    // support dashboard is missing or does not read back, and no report is shared without it. Whoever shares it
    // by hand runs the check first; the script that shares it runs the same check.
    const file = `${C.run_dir}/daily_report.md`;
    const checked = `once python3 ${INFERPILOT}/scripts/daily_report.py check ${file} passes (no report goes out without its model support `
      + 'dashboard; exit 7 says how it gets one)';
    const how = `${who}, ${checked}, as a new issue there, unless that day's is there already; python3 ${INFERPILOT}/scripts/share_daily_report.py `
      + `${file} does all of it (README step 5)`;
    user.push(TIMED_OUT_CALLS.has('director:report')
      ? `the director timed out and may still share ${file}: once it has stopped, share it ${how}`
      : `share ${file} ${how}`);
  }
  if (R.reply_draft_path) {
    const left = R.reply_findings || [];
    user.push(left.length
      ? `read the reply draft against what the run showed before posting it: ${left.map((f) => `${f.claim}: ${f.issue}`).join('; ')}`
        + `${C.reply_check_path ? ` (${C.reply_check_path})` : ''}; the draft: ${R.reply_draft_path}`
      : `post the reply draft on the issue: ${R.reply_draft_path}`);
  }
  if (R.existing_pr_result && R.existing_pr_result.comment_path) {
    // The comment was written before the run knew what would come of its own fix, and promises none: only a
    // run that ends with one has a pull request to link there.
    user.push(`post the comment on ${R.existing_pr_result.prs}, which says what its verification showed: ${R.existing_pr_result.comment_path}`
      + `${status === 'ready_for_review' ? "; once the run's own pull request is open, add its link to that comment" : ''}`);
  }
  for (const s of R.spinoffs) if (s && s.status === 'drafted' && s.draft_path) user.push(`file the issue draft upstream: ${s.draft_path}`);
  if (R.component_issue) {
    user.push(`file the issue draft in ${R.component_issue.component}'s repository, where the root cause is: ${R.component_issue.draft_path}`);
  }
  if (R.knowledge_pr) user.push(`review the curator's pull request to InferPilot: ${R.knowledge_pr}`);
  else if (R.knowledge_patch) {
    // The run directory is the task container's own unless exp_root is a host mount, which is not known here.
    // The command comes last, on a line of its own (indented as the runner's log has its commands), with nothing
    // after it: it is pasted as it stands.
    user.push(`propose the curator's knowledge changes, which the run did not (${R.knowledge_notes || 'see the curator\'s notes'}),`
      + ` from an InferPilot checkout, with the command below. Unless exp_root is on a host mount, ${C.run_dir} goes with the`
      + ' task\'s container: copy it out first, under the same name, which the branch takes, and give the command\'s three'
      + ' paths as they are in the copy:\n'
      + `    python3 scripts/propose_knowledge.py --run-dir ${shq(C.run_dir)}`
      + ` --body ${shq(`${C.run_dir}/knowledge_pr.md`)} --patch ${shq(R.knowledge_patch)}`);
  } else if ((R.knowledge_updates || []).some((u) => u && /(^|\/)knowledge\//.test(String(u.file || '')))) {
    user.push(`the curator's knowledge changes were not proposed and no patch of them was saved (${R.knowledge_notes || 'the curator gave no reason'}):`
      + ` they are only in ${INFERPILOT}/knowledge (git -C ${shq(INFERPILOT)} status -- knowledge), which goes with the task's container:`
      + ' copy the files out, or clear what the script refused and run it again');
  } else if (curatorSilent) {
    // The timeout's own entry (R.attention) speaks of servers and GPUs only.
    user.push(`${R.knowledge_notes}, so what it changed under knowledge/ is not known`
      + `${TIMED_OUT_CALLS.has('curator:learn') ? ': it may still be editing or proposing, so stop it first. Then' : ':'}`
      + ` look at ${INFERPILOT}/knowledge (git -C ${shq(INFERPILOT)} status -- knowledge) and for ${C.run_dir}/knowledge.patch`
      + ` and ${C.run_dir}/knowledge_pr.md. Unless on a host mount, the checkout and the run directory go with the task's`
      + ' container: copy what is there out, and propose it from an InferPilot checkout with scripts/propose_knowledge.py'
      + ' (--patch for a saved patch)');
  }
  for (const a of R.attention) user.push(`clean up before anything else runs there: ${a.issue}${a.worktree ? ` (${a.worktree})` : ''}`);
  if (user.length) out.user = user;
  if (out.rerun_with) stopHandedOn(out.rerun_with);
  return out;
}

// The control file can move the stop while a run goes on, and that is the operator's last word on where the
// task stops. The rerun a result offers goes by it, where the result names no stop of its own: a run started
// with stop_after=Diagnose, whose stop was lifted and which then asked for what its fix needs, is not run
// again only to stop after Diagnose once more. "now" is no place to stop a run that starts over. The file is
// read once more here: a run that ends inside a phase (Spec asks for another client, Setup for the image)
// passed no boundary since the operator last wrote to it. Every result that offers a rerun goes through this,
// the two that are written where they arise as well (askImage, a scan that finds a recent report).
function stopHandedOn(rerun) {
  const stopNow = liveStopAfter();
  // A stop the rerun carries from the task's own definition (the rerun after a model mismatch copies the
  // definition) is the task's, and no stop of the result's: the control file's last word goes over it as well.
  const tasks = !('stop_after' in rerun) || (!!STOP_AFTER && String(rerun.stop_after || '').trim().toLowerCase() === STOP_AFTER);
  if (tasks && stopNow !== STOP_AFTER && stopNow !== 'now') {
    rerun.stop_after = (STOP_PHASES[MODE] || []).find((p) => p.toLowerCase() === stopNow) || '';
  }
  return withoutAnsweredStop(rerun, RAW.answers);
}

// A rerun without a stop means it. A stop an earlier answer named would come back with the answers, which the
// runner merges: it is cleared there too. The request's words are overruled by the empty field itself, which the
// next run takes for the caller's word (intakeStage). The runner merges this patch over the answers as the caller
// gave them, and can only spread an object: answers given as a JSON string are carried in the patch whole, so
// that the others (a model, a script, a workload) are not lost with the stop.
function withoutAnsweredStop(rerun, answers) {
  if (rerun.stop_after !== '' || asObject(answers).stop_after == null) return rerun;
  rerun.answers = { ...(typeof answers === 'string' ? asObject(answers) : {}), ...(rerun.answers || {}), stop_after: null };
  return rerun;
}

// The same for a run the Intake stops with questions, before anything of it exists: where the control file moved
// the stop while the Intake worked, the rerun goes by it. The mode may not be known yet, so the stop goes as the
// operator wrote it, and the next run asks about one that names no phase of its mode. Not where the Intake's
// question is about the stop itself: the answer decides there. `stop` is the one in effect, whether the caller
// gave it as a field, an earlier answer did, or the Intake read it in the request: cleared by the operator, a
// stop that came from an answer or from the request is as obsolete as one given as a field.
function intakeStopHandedOn(rerun, stop, answers, questions) {
  let c = null;
  try {
    c = typeof control === 'function' ? control() : null;
  } catch { /* an unreadable file changes nothing */ }
  const moved = c && typeof c.stop_after === 'string' ? c.stop_after.trim() : null;
  const asked = 'stop_after' in rerun || questions.some((q) => q.field === 'stop_after');
  if (moved === null || asked || moved.toLowerCase() === 'now'
    || moved.toLowerCase() === String(stop || '').trim().toLowerCase()) return rerun;
  rerun.stop_after = moved;
  return withoutAnsweredStop(rerun, answers);
}

// A rollback that did not leave the worktree clean is recorded for a human; returns the note suffix.
function rolledBack(rb, wpId) {
  const clean = !!rb && rb.clean === true;
  if (!clean) {
    R.attention.push({ wp: wpId, worktree: C.worktree,
      issue: rb ? `rollback to ${rb.reset_to} left the worktree unclean` : 'the rollback returned nothing' });
  }
  return rb ? ` (reset to ${rb.reset_to}${clean ? '' : ', worktree not clean'})` : ' (rollback returned nothing)';
}

// Setup, then the stop_after check: a finished run record when the run ends here, else null.
async function start(requireBaseline) {
  const s = await setup(requireBaseline);
  if (s && s.ask) return askImage(s.ask);
  if (s === 'busy') return finish('busy', 'Setup');
  if (!s) return finish('blocked', 'Setup');
  if (stopHere('Setup')) return finish('stopped', 'Setup');
  // A task that can reach a fix is asked here for what Setup found it lacks, before anything else runs: the
  // script that compares the outputs of a model that answers no text questions. One that stops before its fix
  // needs none, and a stop asked for now holds first.
  const stop = liveStopAfter();
  const lacking = BEFORE_A_FIX[MODE] && stop !== 'now' && !BEFORE_A_FIX[MODE].includes(stop) ? outputsLacking() : null;
  if (lacking) {
    note('Setup', 'needs_input', lacking.why);
    R.questions = MODEL_WORD === null ? [lacking, MODEL_ASK()] : [lacking];
    return finish('needs_input', 'Setup');
  }
  return null;
}

// Tasks run on the newest daily image unless the user names one: another image stops the run before it
// creates anything, with the question whether to run on it anyway.
function askImage(img) {
  const cur = img.current || "this container's image";
  const want = img.wanted || 'the newest daily image';
  const why = {
    older: `this container runs ${cur}, older than ${want}, the newest daily image`,
    mismatch: `this container runs ${cur}, not ${want}, the image the task asks for`,
    resumed_elsewhere: `this run was set up on ${want}, and this container runs ${cur}`,
  }[img.verdict] || `this container runs ${cur}, not ${want}`;
  note('Setup', 'needs_input', why);
  const questions = [{ field: 'image_ok', question: `${why}. Run on ${cur} anyway?`,
    why: 'tasks test the newest sglang unless you name an image; a run on another image tests something else',
    options: [true, false] }];
  Object.assign(R, { status: 'needs_input', stopped_at: 'Setup', image: img, questions,
    next: { say: `${why}. To run here anyway, answer image_ok; to run on ${want}, start a container from it (README step 2) and run there.`,
      ask: questions, rerun_with: stopHandedOn({ answers: { image_ok: true } }) } });
  log(`[inferpilot] mode=${MODE} status=needs_input: ${why}`);
  return R;
}

// A port is measured on its source's scenarios with the user's own server and client: when the task's
// client does not run them, the run stops at Spec and asks, before anything is built on a workload nobody gave.
function askWorkload(spec) {
  const gap = String(spec.workload_gap).trim();
  const fallback = String(spec.fallback_client || '').trim();
  note('Spec', 'needs_input', gap);
  R.questions = [{ field: 'client_script', question: `${gap} Which client runs the source's scenarios against the server (absolute path)?`,
    why: "a port is measured on its source's scenarios with the user's own server and client", ...(fallback ? { options: [fallback] } : {}) }];
  return finish('needs_input', 'Spec');
}

// A fix that changes code the server runs is measured against the base: G2 on gsm8k, G5 on the task's client. So
// a fix needs a model and a client, and of a task that names InferPilot's client, the whole workload it runs.
// Intake asks all three of a task that can reach a fix. An issue or a ci run can get this far without them: it
// named a stop before the fix that its route skipped (an existing fix PR has no Diagnose) or that the control
// file lifted. It stops here and asks, before any code changes; null when it lacks nothing.
const FIX_NEEDS = { model_path: 'the model', client_script: 'the client', workload: "the whole workload of InferPilot's client" };
FIX_NEEDS.output_script = "the script that compares the model's outputs"; // where the model answers no text questions
// Setup can take a model that answers text questions for one that does not, and only the user can say so before
// a server is launched: where it is Setup's word that asks for the script, the run asks this as well.
if (MODEL_WORD === null) FIX_NEEDS.output_script += ', or say that the model answers text questions after all (text_model)';
const MODEL_ASK = () => ({ field: 'text_model',
  question: 'Or does the model answer text questions after all? Say true, and no script is needed: G2 then runs gsm8k on it.',
  why: `Setup took ${C.model_path || 'the model'} for one that answers no text questions, by its files and the command that serves it, `
    + 'and can be wrong. Your word stands in its place; the verify engineer, who launches the model, has the last word either way',
  options: ['true'] });
// A model that answers no text questions (a diffusion, speech or embedding model) has no gsm8k to run: G2 for its
// fix is an output comparison, the fix's outputs against the base's on the same inputs and seeds, by the task's
// own test (validation_doctrine.md, G2 for a model that answers no text questions). InferPilot has no template
// for such a test and no role writes one: Setup says what the model is, and a task that can reach a fix without
// the script is asked for it. Returns that question, or null.
function outputsLacking() {
  if (C.text_model !== false || C.output_script) return null;
  return { field: 'output_script', question: OUTPUTS_ASK,
    why: `${C.model_path || 'the model'} answers no text questions, so gsm8k cannot be put to it: a fix that changes code the server runs `
      + "is measured with the task's own output comparison instead, the same inputs and seeds on the base and on the fix; with "
      + 'stop_after set to a phase before the fix, no script is needed' };
}
function askForFix(at) {
  const lacks = ['model_path', 'client_script'].filter((k) => !C[k]);
  // Setup rendered the template the task named with the workload the task had: what that leaves out the template
  // filled with lengths or a concurrency of its own, and G5 would judge the fix on a load nobody chose.
  const gaps = isTemplate(A.client_script) ? templateLoadGaps(A) : [];
  if (gaps.length) lacks.push('workload');
  // Setup asks this of a task that can reach a fix; a run that named a stop before it comes here without.
  const outputs = outputsLacking();
  if (outputs) lacks.push('output_script');
  if (!lacks.length) return null;
  const without = { model_path: 'a model', client_script: 'a client', workload: FIX_NEEDS.workload,
    output_script: "a script that compares the model's outputs" };
  const gate = { model_path: 'G2 on gsm8k', client_script: "G5 on the task's client",
    workload: `G5 on InferPilot's serving benchmark, which runs the task's workload, and the task ${loadGapWords(gaps)}`,
    output_script: "G2 on the task's own output comparison, since the model answers no text questions" };
  const why = `the run reached a fix without ${lacks.map((k) => without[k]).join(' and ')}, and a fix that changes code the server runs `
    + `is measured against the base: ${lacks.map((k) => gate[k]).join(', ')}`;
  note(at, 'needs_input', why);
  const ask = {
    model_path: `Which model should G2 measure the fix on (local path)? ${MODE === 'issue' ? "The reporter's model"
      : 'The model the failing test serves'}, when it is on this machine.`,
    client_script: 'Which script runs the workload that G5 measures the fix on (absolute path)? It reads PORT and writes its logs to OUT_DIR.',
    workload: "Which workload should InferPilot's client run for the fix (input and output lengths, concurrency)?",
    output_script: OUTPUTS_ASK,
  };
  R.questions = lacks.map((k) => ({ field: k, question: ask[k], why }));
  if (outputs && MODEL_WORD === null) R.questions.push(MODEL_ASK());
  return finish('needs_input', at);
}

// true, false, 'busy' when the machine is not free (another InferPilot task holds it, or, but for a scan,
// another job holds one of its GPUs), or {ask} when the image check stopped
// the run (nothing was created in either case).
async function setup(requireBaseline) {
  enter('Setup');
  // The caller's word on the model goes to Setup with the rest of the task: the run's record of its inputs has
  // it, and a retry is matched on it. Setup still says what it finds itself (below).
  if (BEFORE_A_FIX[MODE] && MODEL_WORD !== null) C.text_model = MODEL_WORD;
  const s = await call('director', 'setup', inputs({ require_baseline: requireBaseline, image: IMAGE_WANTED,
    image_ok: IMAGE_OK }), SETUP);
  // A run resumed from Verify is about its run from here on, also where Setup stops it (asItsRun). A goal Setup
  // does not speak of stays as given until the resume restores the definition.
  if (RESUME === 'verify' && s && filled(s.run_task)) {
    asItsRun({ task: s.run_task, goal: typeof s.run_goal === 'string' ? s.run_goal : ASKED.goal });
  }
  if (s && s.lock === 'skipped') return { ask: s.image || {} };
  if (s && s.lock === 'busy') {
    note('Setup', 'busy', `the machine is not free${s.notes ? `: ${s.notes}` : ''}`);
    return 'busy';
  }
  if (!s || !s.run_dir) {
    // a check that could not run (gpu_status.py exit 2) stops here with its reason: waiting would not fix it
    note('Setup', 'fail', (s && s.baseline_status === 'fail' && s.baseline) || 'the director returned no run directory');
    return false;
  }
  // What the worktree rejects of the newest image is kept whole in the result, before any check below can stop the
  // run: a Setup that also lacks a script or a GPU set stops on that, and the rejection is still the diagnosis.
  const rejected = String(s.import_rejected || '').trim();
  if (rejected) R.import_rejected = rejected;
  // GPUs and scripts the user gave win; otherwise every later role uses the ones Setup pinned or rendered.
  const own = (v) => (isTemplate(v) ? '' : String(v || ''));
  // Without an accuracy script of the task's, the run measures with InferPilot's harness, whose sets and their
  // numbers of questions it knows (g2Unsound). A script the task brings measures what it measures.
  ourAccuracy = !own(C.accuracy_script);
  // Setup's record of the baseline's accuracy is taken whole, or not at all (baselineFlaw): an entry dropped for
  // what is wrong with it would leave a set of the baseline out of what a round is held to, or a size unchecked.
  const recorded = Array.isArray(s.baseline_accuracy) ? s.baseline_accuracy : [];
  const flaw = baselineFlaw(recorded);
  C.baseline_accuracy = flaw ? [] : recorded.map((b) => ({ set: String(b.set).trim().toLowerCase(), score: b.score, questions: b.questions }));
  C.base_commit = String(s.base_commit || '').trim();
  C.origin_repo = repoName(s.origin_repo);
  Object.assign(C, { run_dir: s.run_dir, branch: s.branch || C.branch, worktree: s.worktree || C.worktree,
    gpu_ids: String(C.gpu_ids || s.gpu_ids || '').trim(),
    server_script: own(C.server_script) || own(s.server_script),
    client_script: own(C.client_script) || own(s.client_script),
    accuracy_script: own(C.accuracy_script) || own(s.accuracy_script) });
  // What Setup says of the model a fix is measured on: one that answers no text questions has no gsm8k to run
  // (outputsLacking). A Setup that does not say counts the model as one that answers them. The user's word
  // (MODEL_WORD) stands in its place where the caller gave one, either way; the run record says where the two differ.
  const setupSays = s.text_model !== false;
  if (BEFORE_A_FIX[MODE]) C.text_model = MODEL_WORD === null ? setupSays : MODEL_WORD;
  wordAgainstSetup = !!BEFORE_A_FIX[MODE] && MODEL_WORD === true && !setupSays;
  if (wordAgainstSetup) C.text_model_unconfirmed = true; // for the verify engineer, until a round says what the server showed
  if (BEFORE_A_FIX[MODE] && MODEL_WORD !== null && MODEL_WORD !== setupSays) {
    note('Setup', 'text_model', `the task says that the model ${MODEL_WORD ? 'answers' : 'answers no'} text questions (text_model), and Setup `
      + `took it for one that ${setupSays ? 'answers them' : 'answers none'}: the task's word stands until Verify launches the model`);
  }
  const said = `baseline ${s.baseline_status}${s.baseline ? `: ${s.baseline}` : ''}${s.notes ? `; ${s.notes}` : ''}`;
  // What the worktree rejects goes first in a note, which keeps 600 characters (the result has it whole, above).
  const judged = `${rejected ? `the worktree rejects a package of the newest image, which Classify judges: ${rejected}; ` : ''}${said}`;
  // A Setup that failed says why there. One that stopped before its smoke (what a resume checks first) pinned no
  // GPUs and returned no scripts: what it lacks for that is not why the run stops. What the worktree rejects of
  // the newest image is, for every task but a ci task (below).
  if (s.baseline_status === 'fail') {
    note('Setup', 'fail', rejected && MODE !== 'ci' ? `the newest image does not run the worktree: ${rejected}` : judged);
    return false;
  }
  if (!C.gpu_ids) {
    note('Setup', 'fail', 'no GPU set pinned (gpu_ids)');
    return false;
  }
  const unrendered = ['server_script', 'client_script'].filter((k) => isTemplate(A[k]) && !C[k]);
  if (unrendered.length) {
    note('Setup', 'fail', `${unrendered.join(' and ')}: the user took InferPilot's template, and Setup rendered none`);
    return false;
  }
  // G2 runs the same accuracy script for every arm: from the baseline on for a feature or a perf task, in
  // Verify for the fix of an issue or a ci task, which has a model whenever it can reach one.
  const fix = (MODE === 'issue' || MODE === 'ci') && !!C.model_path;
  if ((MODE === 'feature' || MODE === 'perf' || fix) && !C.accuracy_script) {
    note('Setup', 'fail', "no accuracy script: Setup returned neither the task's nor InferPilot's accuracy.sh");
    return false;
  }
  // G2 serves the fix and its baseline with the run's server script: the launch script Setup wrote from the
  // reporter's or the job's own command, or InferPilot's template where they start no server.
  if (fix && !C.server_script) {
    note('Setup', 'fail', 'no server script: Setup returned neither a launch script written from the report or the job, nor '
      + "InferPilot's server template, and G2 has nothing to serve the fix with");
    return false;
  }
  // A ci task whose worktree rejects a package of its lane's newest image goes on to Classify: the guardian is
  // given what was rejected, and makes the lane's own environment before it judges main (director.md, step 3).
  // No other task goes on from such a Setup, whatever baseline it reports: nothing of it would run in that
  // image, and a server that does not start there would read as a problem that is gone.
  // The result has it whole (above): a note keeps 600 characters, so it names the rejection first.
  if (rejected && MODE !== 'ci') {
    note('Setup', 'fail', `the newest image does not run the worktree: ${rejected}`);
    return false;
  }
  if (rejected) C.import_rejected = rejected;
  // G2 holds a feature or a performance change to the baseline Setup measured: the commit it is on and each
  // set's score (g2Unsound). A baseline that comes back without them leaves a round nothing to be held to, so
  // the run stops here, before the work, and not at Verify after it.
  const unplaced = (MODE === 'feature' || MODE === 'perf') && s.baseline_status === 'pass'
    ? [!C.base_commit && 'the commit it is on (base_commit)', flaw && `its accuracy, set by set (baseline_accuracy: ${flaw})`].filter(Boolean) : [];
  if (unplaced.length) {
    note('Setup', 'fail', `Setup measured a baseline and did not return ${unplaced.join(', nor ')}: G2 would have nothing to hold the change to`);
    return false;
  }
  const ok = s.baseline_status === 'pass' || (!requireBaseline && s.baseline_status === 'skip');
  note('Setup', ok ? 'pass' : 'fail', judged);
  return ok;
}

// One work package at a time: implement, then an independent unit + feature-off
// gate; failed rounds feed the test engineer's findings back; after the last round
// the package is rolled back to the last verified commit and the task stops. A gate
// that has no result is no failure: it costs no round and rolls nothing back.
// A call that timed out may still be running in the worktree and on the GPUs: no other agent starts on
// its work package, not another round and not a rollback; it is on the attention list for a human.
// Both it and a gate without a result are `held`: the commit stays where it is, and the run stops for a human.
function stalled(wp, label, commit = '') {
  note('Implement', 'fail', `${wp.id}: ${label} timed out; no further round or rollback, since it may still be running`);
  return { ok: false, held: true, failed_wp: wp.id, commit, reason: `${label} timed out` };
}
// What a unit answer leaves without a result: what it says in `incomplete`, or, when it says nothing
// there and no check failed, the checks it gives as null. A check that ran and failed is a failure,
// whatever else did not run.
function leftOpen(ut) {
  const said = String((ut && ut.incomplete) || '').trim();
  if (!ut || said) return said;
  if (ut.unit_pass === false || ut.feature_off_unchanged === false || ut.fails_without_change === 'no') return '';
  const open = [ut.feature_off_unchanged === null && 'the feature-off check',
    ut.fails_without_change === null && 'the check that the test can fail'].filter(Boolean);
  return open.length ? `${open.join(' and ')} did not run (null in the answer, which named nothing in incomplete)` : '';
}
// A unit gate with checks that have no result, none of those that ran having failed.
const unfinished = (ut) => leftOpen(ut) !== '';
// A unit call is never asked again blind: a retry without what the first one left going could start the
// same tests on the same GPUs. An answer it cannot use, or none, goes to the call that finishes the gate.
const UNIT_ONCE = { attempts: 1, schemaRetries: 0 };
// A unit call that timed out may still be running: the human who cleans up gets the commit and what the
// gate had left going.
function gateTimedOut(wp, label, commit, left = '') {
  R.attention.push({ wp: wp.id, worktree: C.worktree, issue: `${label} timed out: commit ${commit} stays in the worktree, `
    + `unverified${left ? `; what the gate had left without a result before it: ${left}` : ''}` });
  return stalled(wp, label, commit);
}
// Gates and rounds that ended without a result and may have left detached runs on the GPUs.
const leftRunning = [];
// Still without a result after the call that was to finish it: nothing measured went against the change,
// so it is not rolled back; the package stops with its commit, on the attention list for a human.
function noResult(wp, commit, what) {
  const missing = String(what || '').trim() || 'the test engineer returned nothing';
  R.attention.push({ wp: wp.id, worktree: C.worktree, issue: `the unit gate of ${wp.id} has no result (${missing}): `
    + `commit ${commit} stays in the worktree, unverified; stop what the gate left running before reusing its GPUs` });
  note('Implement', 'incomplete', `${wp.id}: the unit gate has no result after the call that was to finish it `
    + `(${missing}); not rolled back`);
  leftRunning.push(`the unit gate of ${wp.id} may have left runs going`);
  return { ok: false, held: true, failed_wp: wp.id, commit, reason: `the unit gate of ${wp.id} has no result` };
}

// What a unit gate started and could not stop still holds this worktree or these GPUs: no fix round, no
// rollback and no other fix works next to it. The package stops with its commit, for a human.
function gateLeftRunning(wp, commit, what) {
  R.attention.push({ wp: wp.id, worktree: C.worktree, issue: `the unit gate of ${wp.id} could not stop what it started (${what}): `
    + `commit ${commit} stays in the worktree; stop it before reusing its GPUs` });
  note('Implement', 'fail', `${wp.id}: the unit gate could not stop what it started (${what}); no further round or rollback next to it`);
  leftRunning.push(`the unit gate of ${wp.id} left running: ${what}`);
  return { ok: false, held: true, failed_wp: wp.id, commit, reason: `the unit gate of ${wp.id} could not stop what it started` };
}

// `existing`: the work packages apply someone else's pull request, which is verified as it is. Nothing of it is
// repaired: a conflict is not resolved, and a gate it fails is its result, not a round's feedback. The answer
// says `theirs` only for those two, which are the pull request's: a missing answer, a missing commit or a
// package blocked for another reason proves nothing against it.
// `over`: the packages are the run's own, added on top of such a pull request (a test the review asked for). They
// are repaired like any package, and the author's commits are left as they are: where the gate of one shows a
// failure of the pull request itself, that is the pull request's too.
async function implementAll(wps, existing, over) {
  enter('Implement');
  const list = Array.isArray(wps) ? wps : [];
  if (list.length === 0) {
    note('Implement', 'fail', 'no work packages');
    return { ok: false, reason: 'no work packages' };
  }
  if (R.done.length + list.length > MAX_WPS) {
    note('Implement', 'fail', `${R.done.length + list.length} work packages exceed args.max_work_packages=${MAX_WPS}`);
    return { ok: false, reason: 'work-package budget exceeded' };
  }
  for (const wp of list) {
    const known = new Set(R.done.map((d) => d.wp));
    const missing = (wp.depends_on || []).filter((d) => !known.has(d));
    if (missing.length) log(`  [inferpilot] ${wp.id} depends on unverified ${missing.join(', ')}; order follows the design`);
    let feedback = '';
    let passed = false;
    let theirs = false;
    for (let round = 0; round <= MAX_FIX_ROUNDS && !passed; round++) {
      const imLabel = `implementer:${wp.id}#${round}`;
      const im = await call('implementer', 'implement', inputs({ work_package: wp, round, feedback,
        ...(existing ? { verify_only: true } : {}), ...(over ? { added_to: over } : {}) }), IMPL, imLabel);
      if (!im && TIMED_OUT_CALLS.has(imLabel)) return stalled(wp, imLabel);
      if (!im) {
        feedback = 'the implementer returned nothing';
        continue;
      }
      if (im.status === 'blocked') {
        feedback = im.notes || 'the implementer reported the work package blocked';
        const conflicts = (im.conflicts || []).map((f) => String(f || '').trim()).filter(Boolean);
        if (existing && conflicts.length) {
          theirs = true;
          feedback = `it no longer applies to the base: conflicts in ${conflicts.join(', ')}${im.notes ? ` (${im.notes})` : ''}`;
        }
        break;
      }
      if (!String(im.commit || '').trim()) {
        feedback = 'the implementer reported done without a commit';
        continue;
      }
      if (im.kernel_handoff && !R.handoffs.some((h) => h.id === `K-${wp.id}`)) {
        R.handoffs.push({ id: `K-${wp.id}`, wp: wp.id, owner: 'kernel_workflow', source: 'implement', ...im.kernel_handoff });
      }
      const utLabel = `test_engineer:${wp.id}#${round}`;
      const unitIns = { work_package: wp, commit: im.commit, unit_test_cmd: im.unit_test_cmd || wp.test,
        time_limit_min: exactMinutes(timeoutFor('test_engineer')), ...(existing ? { verify_only: true } : {}),
        ...(over ? { added_to: over } : {}) };
      let ut = await call('test_engineer', 'unit', inputs(unitIns), UNIT, utLabel, UNIT_ONCE);
      if (!ut && TIMED_OUT_CALLS.has(utLabel)) return gateTimedOut(wp, utLabel, im.commit);
      // What an answer says it could not stop holds the package before anything else is started next to it, the
      // call that would finish the gate included: that call's answer would also take this one's place.
      const leftBy = (a) => (a ? String(a.left_running || '').trim() : '');
      if (leftBy(ut)) return gateLeftRunning(wp, im.commit, leftBy(ut));
      // A gate without its result, checks still to give one or no answer at all, is finished by one more
      // call, which spends no fix round and reads the runs the first one left going.
      if (!ut || unfinished(ut)) {
        const left = ut ? leftOpen(ut) : 'every check: the test engineer returned no answer';
        const finLabel = `${utLabel}+finish`;
        const fin = await call('test_engineer', 'unit', inputs({ ...unitIns, incomplete: left,
          earlier_evidence: (ut && ut.evidence) || '' }), UNIT, finLabel, UNIT_ONCE);
        if (!fin && TIMED_OUT_CALLS.has(finLabel)) return gateTimedOut(wp, finLabel, im.commit, left);
        if (leftBy(fin)) return gateLeftRunning(wp, im.commit, leftBy(fin));
        if (!fin || unfinished(fin)) {
          return noResult(wp, im.commit, fin ? leftOpen(fin) : `the call to finish it returned no answer; before it: ${left}`);
        }
        ut = fin;
      }
      // A unit test proves something only if it can fail: on the parent commit when the package changes
      // behaviour, on a copy of the change broken in one way when it keeps behaviour (a performance
      // change, a kernel swap, a refactor). Only a docs package has nothing to fail.
      const bites = ['parent', 'mutant'].includes(ut.fails_without_change)
        || (ut.fails_without_change === 'n/a' && wp.kind === 'docs');
      if (ut.unit_pass === true && ut.feature_off_unchanged === true && bites) {
        passed = true;
        R.done.push({ wp: wp.id, commit: im.commit, evidence: ut.evidence || '' });
      } else if (ut.unit_pass === true && ut.feature_off_unchanged === true) {
        feedback = `the unit test cannot fail (fails_without_change=${ut.fails_without_change}); make it fail on the parent `
          + `commit, or on a copy of the change broken in one way when the change keeps behaviour`
          + `${ut.failure_summary ? `: ${ut.failure_summary}` : ''}`;
      } else {
        feedback = ut.failure_summary || 'the unit or feature-off gate failed';
        // Someone else's fix is verified as it is: a gate it failed is its result, and no round repairs it. What
        // the run added on top (a test the implementer wrote, where the pull request brought none) is the run's
        // to repair in the next round, and its failure is never the pull request's. A gate that does not say
        // which of the two failed decides nothing against the pull request: a human does.
        if (existing && ut.failed_in === 'pr') {
          theirs = true;
          break;
        }
        if (existing && ut.failed_in !== 'additions') {
          feedback = `${feedback} (the gate does not say whether what failed is the pull request's or what the run added to it)`;
          break;
        }
        // A package of the run's own on top of the pull request: only what its gate places in the pull request
        // is the pull request's; anything else is repaired in the next round, as for any package.
        if (over && ut.failed_in === 'pr') {
          theirs = true;
          break;
        }
      }
    }
    if (!passed && theirs) {
      // The pull request stays on the branch until the comment for it is drafted, which reads the branch
      // (existingFailed): the whole task is rolled back after that, and not this package before it.
      note('Implement', 'fail', `${wp.id}: ${feedback}`);
      return { ok: false, failed_wp: wp.id, reason: feedback, theirs: true };
    }
    if (!passed) {
      const rb = await call('implementer', 'rollback', inputs({ work_package: wp, reason: feedback }),
        ROLLBACK, `implementer:rollback:${wp.id}`);
      note('Implement', 'fail', `${wp.id}: ${feedback}${rolledBack(rb, wp.id)}`);
      return { ok: false, failed_wp: wp.id, reason: feedback };
    }
  }
  note('Implement', 'pass', `verified: ${R.done.map((d) => d.wp).join(', ')}`);
  return { ok: true };
}

// What the verify engineer says after a round that did not say what it left running (PHASE=gpus, round
// "after <n>"): the pinned GPUs still in use, and what of the round's launches it could not stop. A process
// that holds no GPU (a driver, a suite) shows in the second alone, so the answer always has it. The GPUs are
// named twice: in words (in_use, for the user), and by their HIP numbers as a list (in_use_gpus), which is what
// the run compares. Words are not parsed for that: an entry written another way would go unseen.
const ROUND_CLEANUP = S({ in_use: str, in_use_gpus: arr({ type: ['string', 'integer'] }), left_running: str },
  ['in_use', 'in_use_gpus', 'left_running']);
// The pinned GPUs the check before a round names as in use ("GPU 1: VRAM 12%, GPU 40%, pids 777"), by their
// numbers. One it names another way is not read, and excuses nothing after the round.
const gpusNamed = (s) => [...new Set([...String(s || '').matchAll(/\bGPU\s+(\d+)\s*:/g)].map((m) => m[1]))];

// G2 is judged on numbers the verify engineer returns apart from its words (g2), wherever gsm8k is put to the
// change: always for a feature or a performance change, and for a fix that changes code the server runs on a
// model that answers text questions. A round the run accepts has to show them sound:
// - the commit of the change is the one the task branch is at (branchTip), which the run has to know, and not
//   the baseline's;
// - the baseline of a feature or a performance change is the one Setup measured: on the task's base, every set
//   Setup measured, each with the score Setup recorded (C.baseline_accuracy). Only a fix may be compared with
//   another commit (the last one that served the configuration), or have no baseline at all, with the reason:
//   its base can be the server that does not start, and Setup measures none for it;
// - with InferPilot's harness, gsm8k is among the sets, and every set the harness knows has all its questions
//   (G2_TOTALS): a part of a set is a smoke test. A task's own accuracy script measures what it measures;
// - every question is answered on both arms (a set where one got no answer has no score), and the scores are
//   fractions of 1;
// - no set is further below its baseline than its budget, unless the round lists that set's gate among its
//   failures that do not block. The budget is a point, or what the round says the task names for the set. The
//   gate is G2 or an item of the acceptance matrix, never another gate of the run: a stability failure that
//   does not block excuses no loss of accuracy.
// Returns what is wrong, '' when nothing is.
const G2_POINT = 0.01;
// The sets of scripts/eval_accuracy.sh that have a fixed number of questions (its dataset_profile). Not
// longbench_v2, whose size the script takes from a local copy where one is given.
const G2_TOTALS = { gsm8k: 1319, gpqa_diamond: 198, mmlu_pro: 12032, simple_qa: 4326, hle: 2158 };
// How far a round's baseline score may be from the one Setup recorded: the two are one measurement, written twice.
const G2_SAME = 0.0005;
// The gates a set of G2's can be reported under: G2, or an accuracy item of the acceptance matrix (ACC-<n>). No
// other gate of the run, and no other item of the matrix (COR-, PRF-, STB-, CMP-, ENG-, REQ-), says anything of
// accuracy against the baseline: the failure of none of them excuses a loss.
const ACCURACY_GATE = /^(G2|ACC-[\w.-]+)$/i;
// What is wrong with Setup's record of the baseline's accuracy, '' when it is sound: every entry names its set
// once, with a score that is a fraction of 1 and the number of questions the set has. With InferPilot's harness
// the baseline is what a round has to be: gsm8k among the sets, and every set whole.
function baselineFlaw(record) {
  if (!record.length) return 'none returned';
  const seen = new Set();
  for (const b of record) {
    const set = String((b && b.set) || '').trim().toLowerCase();
    if (!set) return 'an entry names no set';
    if (seen.has(set)) return `${set} is there twice`;
    seen.add(set);
    if (!isFraction(b.score)) return `${set}: its score is no fraction between 0 and 1 (${JSON.stringify(b.score)})`;
    if (!(Number.isInteger(b.questions) && b.questions > 0)) {
      return `${set}: it does not say how many questions the set has (${JSON.stringify(b.questions)})${
        ourAccuracy ? '' : "; a task's own accuracy script has to give each set's size and answers in its results (templates/task_definition.md §1.1)"}`;
    }
    const total = ourAccuracy && Object.keys(G2_TOTALS).includes(set) ? G2_TOTALS[set] : 0;
    if (total && b.questions !== total) return `${set}: ${b.questions} questions, and the set has ${total}`;
  }
  return ourAccuracy && !seen.has('gsm8k') ? 'gsm8k is not among its sets' : '';
}
let ourAccuracy = false; // Setup: the task brought no accuracy script of its own
const isFraction = (x) => typeof x === 'number' && Number.isFinite(x) && x >= 0 && x <= 1;
const g2Budget = (s) => (s && s.budget != null ? s.budget : G2_POINT);
const inPoints = (b) => (Math.abs(b - G2_POINT) < 1e-12 ? 'a point' : `${+(b * 100).toFixed(4)} points`);
// `judged`: filled with the sets that were compared with a baseline, each with the budget it was held to.
function g2Unsound(g2, failures, judged = []) {
  if (!g2 || typeof g2 !== 'object' || !Array.isArray(g2.sets) || !g2.sets.length) return 'it gives no scores (g2)';
  const fix = !!BEFORE_A_FIX[MODE];
  const commit = String(g2.commit || '').trim();
  const baseCommit = String(g2.base_commit || '').trim();
  const noBase = String(g2.no_baseline || '').trim();
  const setupBase = String(C.base_commit || '').trim();
  const measured = fix ? [] : (C.baseline_accuracy || []); // what Setup recorded of the baseline, set by set
  if (!commit) return 'its scores name no commit of the change (g2.commit)';
  // A rollback that named no commit leaves the branch somewhere the run does not know: no score can be placed.
  if (!branchTip) return `the run does not know which commit the task branch is at (the implementer's last rollback named none), and cannot place the scores of ${commit}`;
  if (!sameCommit(commit, branchTip)) return `its scores are of ${commit}, and the commit under verification is ${branchTip}`;
  if (baseCommit && sameCommit(baseCommit, commit)) return `the baseline it names is the change's own commit (${commit})`;
  if (!fix && !setupBase) return 'Setup returned no commit of the baseline it measured (base_commit), and the baseline the round names cannot be held to it';
  if (!fix && baseCommit && !sameCommit(baseCommit, setupBase)) {
    return `the baseline it names is ${baseCommit}, and the one Setup measured is the task's base, ${setupBase}`;
  }
  if (!fix && noBase) return `it says that there is no baseline (${noBase}), and Setup measured one: only a fix can be without`;
  if (!fix && !measured.length) return 'Setup returned no accuracy of the baseline (baseline_accuracy), and the scores the round gives of it cannot be held to it';
  const names = g2.sets.map((s) => String((s && s.set) || '').trim().toLowerCase());
  // One entry for a set: two of them would be two results of one measurement, and the round held to either.
  const twice = names.find((n, i) => n && names.indexOf(n) !== i);
  if (twice) return `${twice} is among its sets twice`;
  if (ourAccuracy && !names.includes('gsm8k')) {
    return `gsm8k is not among its sets (${names.filter(Boolean).join(', ') || 'none named'}), and InferPilot's harness puts it to every change`;
  }
  const missing = measured.map((b) => b.set).filter((set) => !names.includes(set));
  if (missing.length) return `Setup measured the baseline on ${missing.join(', ')} as well, and the round gives no numbers of ${missing.length > 1 ? 'them' : 'it'}`;
  // Only a failure that does not block excuses a set below its budget. A blocking one makes no accepted round
  // (verifyLoop reads all_pass by it), and excuses nothing here either.
  const excused = new Set((failures || []).filter((f) => f.blocking === false).map((f) => String(f.gate || '').trim()));
  let checked = 0; // the sets whose numbers the round is held to: every one but a report-only item listed as failed
  for (const s of g2.sets) {
    const name = String((s && s.set) || '').trim() || 'a set without a name';
    const gate = String((s && s.gate) || '').trim() || 'G2';
    if (!ACCURACY_GATE.test(gate)) {
      return `${name}: it is reported under ${gate}, which is no gate of accuracy: a set is G2's, or an accuracy item of the acceptance matrix's (ACC-<n>)`;
    }
    // A report-only item of the acceptance matrix that the round lists as failed without blocking stops nothing,
    // whatever became of its run: a miss, a question unanswered, a harness that ended without its report. It is
    // the round's own report, and its numbers are held to nothing. Not gsm8k, which every change answers for
    // with InferPilot's harness, and no set of G2's own.
    if (gate.toUpperCase() !== 'G2' && excused.has(gate) && !(ourAccuracy && name.toLowerCase() === 'gsm8k')) continue;
    checked += 1;
    const asked = Number(s && s.questions);
    if (!s || !(Number.isInteger(asked) && asked > 0)) return `${name}: it does not say how many questions the set has`;
    const known = Object.keys(G2_TOTALS).includes(name.toLowerCase());
    const total = ourAccuracy && known ? G2_TOTALS[name.toLowerCase()] : 0;
    if (total && asked !== total) return `${name}: ${asked} questions, and the set has ${total}: a part of a set is a smoke test, not a result`;
    if (Number(s.answered) !== asked) {
      return `${name}: the change answered ${JSON.stringify(s.answered)} of ${asked} questions, and a set where a question got no answer has no score`;
    }
    if (!isFraction(s.fix)) return `${name}: the change's score is no fraction between 0 and 1 (${JSON.stringify(s.fix)})`;
    if (s.base == null) {
      if (!fix) return `${name}: it gives no score of the baseline, which Setup measured`;
      if (!noBase) return `${name}: it gives no score of the baseline, and no reason why there is none (g2.no_baseline)`;
      // A baseline that ran and left questions unanswered has no score either, and is not a fix without a baseline.
      if (s.base_answered != null) {
        return `${name}: the baseline answered ${JSON.stringify(s.base_answered)} of ${asked} questions and has no score: it ran, so the fix is not one without a baseline`;
      }
      continue;
    }
    if (noBase) return `${name}: it gives a score of the baseline, and says that there is none (${noBase})`;
    if (!isFraction(s.base)) return `${name}: the baseline's score is no fraction between 0 and 1 (${JSON.stringify(s.base)})`;
    if (!baseCommit) return `${name}: the baseline's score names no commit (g2.base_commit)`;
    if (Number(s.base_answered) !== asked) return `${name}: the baseline answered ${JSON.stringify(s.base_answered)} of ${asked} questions`;
    // A feature's baseline is Setup's measurement: the round copies it, and measures none of its own.
    const setup = measured.find((b) => b.set === name.toLowerCase());
    if (!fix && !setup) return `${name}: Setup measured no baseline of it, and the round gives one (${s.base})`;
    if (setup && Math.abs(s.base - setup.score) > G2_SAME) return `${name}: it gives the baseline's score as ${s.base}, and Setup measured ${setup.score}`;
    if (setup && setup.questions !== asked) return `${name}: ${asked} questions, and Setup's baseline has ${setup.questions}`;
    const budget = g2Budget(s);
    if (!isFraction(budget) || budget >= 1) return `${name}: its budget is no fraction between 0 and 1 (${JSON.stringify(s.budget)})`;
    // The change is judged against the score Setup measured, where there is one, not against the round's copy of
    // it: a copy rounded down by less than G2_SAME would let a loss just past the budget through.
    const base = setup ? setup.score : s.base;
    if (s.fix < base - budget - 1e-9 && !excused.has(gate)) {
      return `${name}: ${s.fix} is more than ${inPoints(budget)} below the baseline's ${base}, and ${gate} is not among the round's failures that do not block`;
    }
    judged.push({ set: name, budget });
  }
  // A report-only item is an addition to what every change answers for. A round whose every set is one it lists
  // as failed has put no number to the change (a task's own accuracy script names its sets as it likes).
  if (!checked) return 'every set it gives is a report-only item that the round lists as failed: no number of the change is held to anything';
  return '';
}

// Verify against the same-pattern baseline; a failure goes to the investigator,
// whose verdict decides: fix work packages (implemented, then re-verified), a
// baseline bug (recorded; the gate is re-judged on what remains) or a stop.
// A Verify that ended without a result (verifyUnfinished) can run again on the same commit (resume_from=verify).
// `existing`: the pull requests under verification, someone else's fix. What they fail is theirs: the answer says
// so (`theirs`), and nothing is repaired on top of them.
let verifyUnfinished = false;
// The run ended there, blocked, with nothing measured against the change: its report says so (runState), and
// its result offers to run Verify again (nextSteps).
const endedUnfinished = (status, at) => status === 'blocked' && at === 'Verify' && verifyUnfinished;
async function verifyLoop(extraGates, existing) {
  for (let round = 0; ; round++) {
    enter('Verify');
    // Another job on a pinned GPU does not stop a correctness round, but the user hears of it before it starts.
    const gpus = await call('verify_engineer', 'gpus', inputs({ round }), GPU_CHECK, `verify_engineer:gpus#${round}`);
    const inUse = gpus ? String(gpus.in_use || '').trim() : '';
    if (inUse) {
      note('Verify', 'warning', `another job uses a pinned GPU: ${inUse}`);
      log(`  [inferpilot] warning: another job uses a pinned GPU before Verify round ${round}: ${inUse}`);
    } else if (!gpus) {
      log(`  [inferpilot] the pinned GPUs were not checked before Verify round ${round}: the check returned nothing`);
    }
    // An answer that does not say whether the round left anything running (left_running) is not taken for one
    // that cleaned up. Before anything works on these GPUs or in this worktree again, the verify engineer stops
    // what the run left there and checks the GPUs, as before every round (PHASE=gpus, round "after <n>"), and
    // says what it could not stop. Nothing is confirmed where that gives no answer, where it could not stop
    // something, or where a GPU that was idle before the round is in use after it (one the round still holds,
    // as the round itself is asked to judge it; compared by the GPUs' numbers, and held where the answer does
    // not give them all). The reason is then in `unconfirmed`: the round is not run again, nothing is
    // investigated, repaired or rolled back, and no lead is confirmed there (leftRunning). Asked once for an answer.
    let unconfirmed = '';
    const asked = new Set();
    const stopped = async (answer) => {
      if (typeof answer.left_running === 'string' || asked.has(answer)) return !unconfirmed;
      const label = `verify_engineer:gpus#after${round}${asked.size ? '+time' : ''}`;
      asked.add(answer);
      const after = await call('verify_engineer', 'gpus', inputs({ round: `after ${round}` }), ROUND_CLEANUP, label);
      const left = after ? String(after.left_running || '').trim() : '';
      const held = after ? String(after.in_use || '').trim() : '';
      // The numbers of the GPUs in use: every entry a HIP number, none where the words name one, and no GPU the
      // words name by its number left out.
      const ids = after ? [...new Set((after.in_use_gpus || []).map((g) => String(g).trim()))] : [];
      const unread = ids.some((g) => !/^\d+$/.test(g)) || (!!held && !ids.length) || gpusNamed(held).some((g) => !ids.includes(g));
      const fresh = ids.filter((g) => !gpusNamed(inUse).includes(g));
      const unsaid = `Verify round ${round} did not say whether what it started has stopped (left_running), and `;
      if (!after) unconfirmed = `${unsaid}the check after it gave no answer`;
      else if (left) unconfirmed = `${unsaid}the check after it could not stop ${left}`;
      else if (unread) unconfirmed = `${unsaid}the check after it does not name every GPU in use by its number (${held || ids.join(', ')}; in_use_gpus: ${JSON.stringify(after.in_use_gpus)})`;
      else if (fresh.length) unconfirmed = `${unsaid}GPU ${fresh.join(', ')}, not in use before it, is in use after it (${held})`;
      else if (ids.length) note('Verify', 'warning', `another job uses a pinned GPU after round ${round}, as before it: ${held}`);
      if (unconfirmed) {
        leftRunning.push(unconfirmed);
        ATTENTION.push({ call: `verify_engineer#${round}`, issue: `${unconfirmed}: stop what it left before reusing its GPUs` });
      }
      return !unconfirmed;
    };
    // A round with more time runs whole again: its suites are judged together.
    const t = await callWithTime({
      role: 'verify_engineer', sub: 'verify', grantKey: 'verify_engineer', what: 'the round', label: `verify_engineer#${round}`,
      schema: VERIFY, opts: ONE_SESSION, ins: (limit) => inputs({ extra_gates: extraGates || [], round, time_limit_min: limit }),
      // The task asked for G3 (stress): the round that runs it gets the days it asks for, with no timeout from the user.
      mostMs: STRESS ? STRESS_ROUND_MS : 0,
      // A round that could not stop what it started is not asked again with more time next to it: its answer
      // goes to the check below as it is. Nor is one that does not say: asked again, the round starts at once
      // on these GPUs, so what it left is stopped and checked first, and the round is held where that fails.
      needs: async (r) => {
        if (String(r.left_running || '').trim() || r.all_pass === true || (r.failures || []).some((f) => f.blocking !== false)) return 0;
        return Number(r.needs_min) > 0 && (await stopped(r)) ? r.needs_min : 0;
      },
    });
    if (t.needs) {
      note('Verify', 'fail', `the round needs ${t.needs} min; its limit is ${t.limit} min (${t.short})`);
      leftRunning.push(`Verify round ${round} stopped for time and may have left its servers running`);
      return { ok: false, reason: `out of time: the round needs ${t.needs} min` };
    }
    const v = t.r;
    if (!v) {
      note('Verify', 'fail', 'the verify engineer returned nothing');
      leftRunning.push(`Verify round ${round} may have left its servers running`);
      ATTENTION.push({ call: `verify_engineer#${round}`, issue: `Verify round ${round} returned no answer and may have left its `
        + 'servers running: stop them before reusing its GPUs' });
      verifyUnfinished = true;
      return { ok: false, reason: 'no verification result' };
    }
    if (v.ledger_path) C.ledger_path = v.ledger_path;
    // A blocking failure is a failure whatever all_pass says. An answer that gives both is read by the failure,
    // here, once: what is asked of a round that is not accepted, what its numbers are held to and where its
    // failure goes are then decided alike, and no round is accepted over a gate it reports as failed.
    const contradicted = v.all_pass === true ? (v.failures || []).filter((f) => f.blocking !== false).map((f) => f.gate) : [];
    if (contradicted.length) {
      note('Verify', 'warning', `round ${round} says that every gate passes (all_pass) and lists a blocking failure (${contradicted.join(', ')}): `
        + 'the failure stands');
      v.all_pass = false;
    }
    // What the round started and could not stop still holds the GPUs or the worktree. A round that failed is
    // followed by an investigation, a repair or a rollback, which work there: none of them starts next to it.
    // One that passed goes on, and the measurement after it checks the GPUs itself.
    const leftOn = String(v.left_running || '').trim();
    const passedRound = v.all_pass === true || ((v.failures || []).length > 0 && !(v.failures || []).some((f) => f.blocking !== false));
    if (leftOn) {
      leftRunning.push(`Verify round ${round} left running: ${leftOn}`);
      ATTENTION.push({ call: `verify_engineer#${round}`, issue: `Verify round ${round} could not stop what it started (${leftOn}): `
        + 'stop it before reusing its GPUs' });
      if (!passedRound) {
        const why = `the round could not stop what it started (${leftOn}): nothing is investigated, repaired or rolled back next to it`;
        note('Verify', 'fail', why);
        return { ok: false, reason: why };
      }
    }
    // A round that is not accepted is asked what it left (stopped, above), by whatever refuses it: its failures,
    // or a pass that the checks below do not accept.
    const refused = () => stopped(v);
    if (!passedRound) await refused();
    // One that asked for more time and was not run again, because it could not stop what it started or because
    // what it left is not known to have stopped, is unfinished: its gates did not all run. That holds whatever
    // its failures say. With only failures that do not block it would count as passed, and go on to Performance
    // and Review with gates it never ran and a process it left behind. It has no failure to investigate either:
    // a human looks at the GPUs first.
    const wantsTime = v.all_pass !== true && Number(v.needs_min) > 0 && !(v.failures || []).some((f) => f.blocking !== false);
    if (wantsTime && (leftOn || unconfirmed)) {
      const why = `the round needs ${v.needs_min} min more and is not run again: ${
        leftOn ? `it could not stop what it started (${leftOn})` : unconfirmed}`;
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    // A failure that is someone else's pull request's (existing).
    const theirs = (reason) => ({ ok: false, theirs: true, reason });
    // What this round's diff says of a fix, for G5 and for the roles after it. A round that does not say counts
    // as one whose fix changes code the server runs, whatever an earlier round said: its fix is measured.
    if (BEFORE_A_FIX[MODE]) C.server_code_changed = v.server_code_changed !== false;
    // Whoever launched the model has said what it is: the user's word on it is confirmed, or corrected (below).
    if (typeof v.text_model === 'boolean') delete C.text_model_unconfirmed;
    // Setup says what the model is, and no fix for one that answers no text questions starts without the task's
    // output comparison (outputsLacking). The verify engineer, who has the server, has the last word either way,
    // for the later rounds and the report; a round that does not say leaves what is known. A round that finds
    // such a model all the same, where Setup took it for one that answers them, had no gsm8k to run and nothing
    // to compare its outputs with: its fix has no G2, and the round passes nothing, whatever it reports.
    if (BEFORE_A_FIX[MODE] && typeof v.text_model === 'boolean') C.text_model = v.text_model;
    if (C.server_code_changed && outputsLacking()) {
      await refused();
      const why = 'the model answers no text questions, and the task names no output_script: G2 has no gsm8k to run on it and no test '
        + "of the task's to compare the fix's outputs with. Name the script (output_script), and run the task again";
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    const failures = v.failures || [];
    const blocking = failures.filter((f) => f.blocking !== false);
    // An accuracy problem is fixed when its score comes back. The verify engineer measures that apart from G2's
    // gsm8k against the base, as gates.accuracy_claim, and a round is accepted only with its pass, whichever way
    // the round is accepted (all gates passing, or failures that do not block): not one that left it out or did
    // not run it (the fix changed a test alone, say its threshold), not one where it failed without blocking.
    const claimGate = String((v.gates || {}).accuracy_claim || '').trim();
    // The fix's own gates: what the task is there to fix (the reproduction, the failing test, the score to restore).
    const ownGates = [...(extraGates || []).map((g) => g.gate), ...(C.accuracy_claim ? ['accuracy_claim'] : [])];
    const own = (fs) => fs.filter((f) => ownGates.includes(String(f.gate || '').trim()));
    // With the task's script, G2 of such a model is the comparison the script makes, and a round is accepted only
    // on its result, whichever way the round is accepted: a pass, or outputs kept where the run has no baseline
    // to compare them with (verify_engineer.md). Not on a G2 the round left out or did not run: the script the
    // task names is no evidence until it has compared something.
    const compared = String((v.gates || {}).G2 || '').trim();
    // The second result is the documented one and nothing looser: the outputs that were kept and the directory
    // they are in, with "no baseline" and why. A G2 that says it did not run or that it failed is neither,
    // whatever else it says; nor is a comparison the round lists among its failures, blocking or not: what the
    // user's script reports on fixed inputs and seeds is excused by no known issue (verify_engineer.md).
    const keptOutputs = /\bno baseline\b/i.test(compared) && /\boutputs\/fix-/.test(compared) && !/^(not[ _-]?run|fail|skip)/i.test(compared);
    const comparisonFailed = failures.some((f) => String(f.gate || '').trim() === 'G2');
    if (C.server_code_changed && C.text_model === false && (v.all_pass === true || (failures.length && !blocking.length))
      && (comparisonFailed || !(/^pass\b/i.test(compared) || keptOutputs))) {
      await refused();
      const why = `the model answers no text questions, and the round was accepted without the result of its output comparison: G2 is ${
        compared ? `"${compared}"` : 'not reported'}${comparisonFailed ? ', and the round lists it among its failures' : ''}. `
        + "G2 of such a fix is the task's output_script, run on the base and on the fix";
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    // The user's word made the model one that answers text questions where Setup took it for one that answers
    // none (wordAgainstSetup), and the run asked for no output comparison on that word alone. Whoever launches
    // the model says which it is: the verify engineer is told that the word is not confirmed yet
    // (text_model_unconfirmed), and a round is accepted there only once a round's answer has said text_model, as
    // the server showed it, and with a G2 that ran. Said false, the task lacks its output comparison (above).
    // What G2's words say beyond that is the verify engineer's report, as for any fix: the run reads no scores
    // out of prose, which cannot show that a measurement was complete, or the fix's own.
    const ranG2 = !!compared && !/^(not[ _-]?run|skip)/i.test(compared);
    if (C.server_code_changed && wordAgainstSetup && C.text_model !== false && (v.all_pass === true || (failures.length && !blocking.length))
      && (C.text_model_unconfirmed || !ranG2)) {
      await refused(); // a pass that is refused is asked what it left running, like the others (above)
      const why = 'the task says that the model answers text questions (text_model) where Setup took it for one that answers none, and the '
        + `round was accepted ${C.text_model_unconfirmed ? 'without saying which the server showed (text_model)' : "without gsm8k's result on it"}`
        + `: G2 is ${compared ? `"${compared}"` : 'not reported'}. The word stands once the verify engineer, who launches the model, has `
        + 'said the same and put gsm8k to it; where the model answers none after all, name its output comparison (output_script)';
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    // G2 on its numbers (g2Unsound), wherever gsm8k is put to the change. The words of gates.G2 are the round's
    // report; what the run accepts is what the numbers show, and a round that gives none has shown nothing.
    const g2Due = (!BEFORE_A_FIX[MODE] || C.server_code_changed) && C.text_model !== false;
    const held = g2Due && (v.all_pass === true || (failures.length > 0 && !blocking.length));
    const judged = [];
    const unsound = held ? g2Unsound(v.g2, failures, judged) : '';
    if (unsound) {
      await refused();
      const why = `the round was accepted, and G2's numbers do not bear it out: ${unsound}. G2 is `
        + `${compared ? `"${compared}"` : 'not reported'} in words; the run goes by the scores, the answers and the commits in g2`;
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    // A budget other than a point is the user's to name (acceptance.md §1.1), and the round's word is all the run
    // has that the task names it. The record says which set was judged on which, for the reviewer and the report:
    // only of sets that were compared with a baseline, not of a fix's score that has none or of a report-only
    // item that was held to nothing.
    const budgets = judged.filter((j) => Math.abs(j.budget - G2_POINT) > 1e-12);
    if (budgets.length) {
      note('Verify', 'budget', `G2 judged ${budgets.map((j) => `${j.set} on a budget of ${inPoints(j.budget)}`).join(', ')}, which the round says `
        + "the task names: a budget other than a point is the user's to give (goal), and no role's");
    }
    if (C.accuracy_claim && (v.all_pass === true || (failures.length && !blocking.length)) && !/^pass\b/i.test(claimGate)) {
      await refused();
      note('Verify', 'fail', `the failure is an accuracy problem, and the round was accepted without the score coming back `
        + `("${C.accuracy_claim}"): accuracy_claim is ${claimGate ? `"${claimGate}"` : 'not reported'}`);
      // An answer at odds with itself shows nothing against anyone's fix, someone else's pull request included:
      // the gate was left out or not run, or it says that it failed in a round that lists no blocking failure
      // for it. The run reads no score out of those words, and stops for a human. A score short of the claim is
      // a blocking failure of its gate (verify_engineer.md): that one is investigated, and placed there in the
      // pull request or in what the run added to it.
      return { ok: false, reason: 'the round was accepted without the score the fix must restore' };
    }
    // G3 runs only when the task asks, and a task that asked is not accepted without it. With stress on, a round
    // that is accepted, whichever way, gives G3's result in gates: a pass, with the commit it ran on (G3 runs once
    // in a run, and a later round reports the earlier one's), or a failure that known_issues holds as the
    // baseline's, which the round lists without blocking. Not a G3 the round left out, did not run (an approved
    // spec without a row for it, say) or reports at odds with its failures: two days that never ran show nothing
    // of the server. The result begins with the word, pass or fail, and the word is read in any of its forms
    // (passed, passes, passing; failed, fails, failing, failure, failures): a round is not refused over the form
    // of a word, when its G3 took two days and more to run.
    const stressGate = String((v.gates || {}).G3 || '').trim();
    const stressListed = failures.some((f) => String(f.gate || '').trim() === 'G3');
    const stressPassed = /^pass(?:ed|es|ing)?\b/i.test(stressGate);
    const stressFailed = /^fail(?:ed|s|ing|ures?)?\b/i.test(stressGate);
    if (STRESS && (v.all_pass === true || (failures.length && !blocking.length)) && !(stressListed ? stressFailed : stressPassed)) {
      await refused();
      const why = `stress is on, and the round was accepted without G3's result: G3 is ${stressGate ? `"${stressGate}"` : 'not reported'}`
        + `${stressListed ? ', and the round lists it among its failures' : ''}. The workload stress test runs once in a run, and every `
        + 'round after it gives its result with the commit it ran on';
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    if (v.all_pass === true || (failures.length && !blocking.length)) {
      const missed = failures.filter((f) => f.blocking === false).map((f) => f.gate).join(', ');
      note('Verify', 'pass', `${v.summary || 'all blocking gates pass'}${missed ? `; missed without blocking: ${missed}` : ''}`);
      return { ok: true };
    }
    const failing = blocking.map((f) => `${f.gate}${f.failure_class ? `:${f.failure_class}` : ''}`).join(', ');
    note('Verify', 'fail', failing || v.summary || 'gates failed');
    // A fix whose change could not be put into effect on this machine (a version that does not install here) was
    // not measured, and no change to the code repairs that: nothing is investigated, and a human decides.
    const unset = blocking.filter((f) => String(f.failure_class || '').trim().toLowerCase() === 'environment');
    if (unset.length) {
      const why = `the fix's change could not be put into effect on this machine (${unset.map((f) => f.gate).join(', ')}): `
        + `${unset[0].evidence || unset[0].counts || 'see the round'}; nothing was measured, and a human decides`;
      note('Verify', 'fail', why);
      return { ok: false, reason: why };
    }
    if (round >= MAX_INVESTIGATE) return { ok: false, reason: `investigation budget exhausted (${failing})` };
    // The investigator runs controls on these GPUs: none starts where the round may still hold them.
    if (unconfirmed) {
      note('Verify', 'fail', `${unconfirmed}: nothing is investigated or repaired next to it`);
      return { ok: false, reason: unconfirmed };
    }

    enter('Investigate');
    const integratedKernels = R.handoffs.filter((h) => h.status === 'integrated')
      .map((h) => ({ handoff: h.id, wp: h.integrated_wp, commit: h.commit }));
    const inv = await call('investigator', 'investigate',
      inputs({ failures: blocking, round, integrated_kernels: integratedKernels, ...(existing ? { verify_only: true } : {}) }),
      INVESTIGATE, `investigator#${round}`);
    if (!inv) {
      note('Investigate', 'fail', 'the investigator returned nothing');
      return { ok: false, reason: 'no investigation result' };
    }
    note('Investigate', inv.verdict, inv.summary || '');
    if (inv.verdict === 'baseline_bug') {
      // The output comparison of a model that answers no text questions runs the user's script on fixed inputs
      // and seeds: a difference it reports is never the baseline's to keep. Where the base differs from itself
      // as much, the script cannot tell the fix from noise, and a known issue would excuse every later miss:
      // none is recorded, and a human decides, with the script.
      if (C.text_model === false && C.output_script && blocking.some((f) => String(f.gate || '').trim() === 'G2')) {
        const why = "the output comparison (G2) differs by more than the task's output_script tolerates, and the investigator finds the same "
          + 'on the base: no known issue excuses a difference the comparison reports. As it stands the script cannot tell the fix from '
          + 'noise: a human decides';
        note('Investigate', 'fail', why);
        return { ok: false, reason: why };
      }
      // What the task is there to fix fails on the base by definition. A gate of the fix's own that still fails
      // is the fix not fixing, never a known issue: recorded as one, it would be excused in the next round.
      const mine = own(blocking).map((f) => f.gate);
      if (mine.length) {
        note('Investigate', 'fail', `${mine.join(', ')} still fails with the fix as it does on the base: that is the failure the task is `
          + 'to fix, not a known issue. A human decides: for a score, whether the threshold itself was wrong');
        // Where the investigator places that failure in what the run added on top of someone else's pull
        // request, it is not the pull request's: with no repair to make, a human decides.
        const reason = `the fix does not fix: ${mine.join(', ')} still fails with it, as on the base`;
        return existing && inv.in_additions === true ? { ok: false, reason } : theirs(reason);
      }
      if (inv.known_issue) R.known_issues.push(inv.known_issue);
      continue;
    }
    if (inv.verdict === 'kernel_regression') {
      const back = await rejectKernels(inv.kernel_handoffs || [], inv.counterexample || inv.summary || '');
      if (!back.ok) return { ok: false, at: back.at, reason: back.reason };
      continue;
    }
    // Someone else's fix is verified as it is: what it lacks goes into the comment for it, not onto the branch.
    // That holds for a failure the investigator can explain, and for one whose mechanism is not found while the
    // controls show it is the change's (attributed). An inconclusive comparison, a baseline control that was
    // interrupted or ended another way, decides nothing against the pull request: a human does, as for any fix.
    // What fails in the run's own additions on top of it (a test it wrote, a change the review asked for) is not
    // the pull request's: that is repaired below, as for any fix.
    if (existing && inv.in_additions !== true
      && (inv.verdict === 'fix_needed' || (inv.verdict === 'inconclusive' && inv.attributed === true))) {
      return theirs(`${failing || 'a gate failed'}${inv.summary ? `: ${inv.summary}` : ''}`);
    }
    if (inv.verdict === 'fix_needed' && Array.isArray(inv.work_packages) && inv.work_packages.length) {
      const fix = await implementAll(inv.work_packages, undefined, existing);
      // A repair package whose gate shows a defect of the pull request failed in Implement: the fall-back is
      // recorded there, and a stop named for Implement holds there.
      if (!fix.ok) return fix.theirs ? { ...theirs(fix.reason), at: 'Implement' } : { ok: false, reason: `fix ${fix.failed_wp || ''} failed: ${fix.reason}` };
      const afterFix = stopAt('Implement');
      if (afterFix) return afterFix;
      const ks = await kernelStage(); // hand-offs a fix raised
      if (ks.held) return { ok: false, at: 'Kernel', reason: ks.held };
      const afterKernel = stopAt('Kernel');
      if (afterKernel) return afterKernel;
      continue;
    }
    return { ok: false, reason: 'investigation inconclusive' };
  }
}

// An integrated kernel that fails InferPilot's gates goes back to the functional kernel (its commit is
// reverted). With a back end it is handed back once more, the failing case added to its tests, and
// integrated again only if the back end passes it; otherwise it ends `rejected`.
async function rejectKernels(ids, counterexample) {
  const hs = R.handoffs.filter((h) => ids.includes(h.id) && h.status === 'integrated');
  if (!hs.length) {
    note('Investigate', 'fail', `kernel_regression names no integrated kernel (${ids.join(', ') || 'none'})`);
    return { ok: false, reason: 'kernel_regression without an integrated kernel' };
  }
  for (const h of hs) {
    const rb = await call('implementer', 'rollback', inputs({
      work_package: { id: h.integrated_wp, goal: `back to the functional kernel of ${h.id}`, test: '' },
      revert: h.commit, reason: `the integrated kernel fails InferPilot's gates: ${counterexample}`,
    }), ROLLBACK, `implementer:revert:${h.id}`);
    const suffix = rolledBack(rb, h.integrated_wp);
    if (!rb || rb.clean !== true) {
      note('Investigate', 'fail', `${h.id}: could not go back to the functional kernel${suffix}`);
      return { ok: false, reason: `revert of ${h.id} failed` };
    }
    R.done = R.done.filter((d) => d.wp !== h.integrated_wp);
    h.counterexamples = [...(h.counterexamples || []), counterexample];
    const retry = (h.retries || 0) < 1;
    h.status = retry ? undefined : 'rejected'; // undefined: pending again for the Kernel stage
    if (retry) h.retries = (h.retries || 0) + 1;
    note('Investigate', 'kernel_rejected', `${h.id}: back to the functional kernel${suffix}`
      + `${retry ? '; handed back once with the failing case' : '; rejected after its retry'}`);
  }
  const ks = await kernelStage();
  return ks.held ? { ok: false, at: 'Kernel', reason: ks.held } : { ok: true };
}

// What G5 judges where no gain is claimed (validation_doctrine.md, G5 for a feature, G5 for a fix): the change
// is measured all the same, and the measurement shows that it costs no speed.
const NO_SLOWER = "no gain is claimed: no slower than the baseline beyond the noise band, on the run's client";

// G5 for a fix (validation_doctrine.md). `when` says when a mode measures: true always (a feature, a perf task,
// a performance problem, whose number must come back whatever its fix changes), 'fix' when the fix changes code
// the server runs. The verify engineer reads that from the fix's diff, as it does for G2: a fix to tests,
// documentation or CI files alone is not measured. Any other file counts as code the server runs, by its path:
// whether the server in fact runs it is not judged. A fix whose last Verify round did not say so is measured.
const NOT_MEASURED = 'not run: no code the server runs changed';
const unmeasured = (when) => when === 'fix' && C.server_code_changed === false;
// The claim the reviewer reads: none where G5 did not run.
const claimNow = (claim, when) => (unmeasured(when) ? '' : claim || '');
let routeSkipsPerf = false;

// Performance where the task measures: what performance() returns, or {ok, skipped} for a fix G5 does not
// measure, which the run record says once. The route is logged again whenever that changes: a change the review
// asks for can add code the server runs to a fix that had none, and take it away again.
async function measure(claim, when) {
  const skip = unmeasured(when);
  if (skip !== routeSkipsPerf) {
    routeSkipsPerf = skip;
    logRoute(routeOf().filter((t) => !skip || t !== 'Performance'));
  }
  if (!skip) return performance(claim);
  if (!R.phases.some((p) => p.phase === 'Performance' && p.verdict === 'not_run')) note('Performance', 'not_run', NOT_MEASURED);
  log(`  [inferpilot] G5 ${NOT_MEASURED}: the fix is not measured for speed`);
  return { ok: true, skipped: true };
}

async function performance(claim) {
  enter('Performance');
  const p = await call('perf_engineer', 'perf_eval', inputs({ claim: claim || '' }), PERF);
  // A measurement counts only on the fixed workload and on the path the task targets; with held_out, a
  // gain counts only if it also holds at the held-out operating point nobody tuned on. One not run (another
  // job on the machine) is no evidence either way: nothing is judged or dropped on it.
  const notRun = !!p && String(p.not_run || '').trim();
  const trusted = !!p && !notRun && p.workload_unchanged === true && p.path_ok === true;
  const reproduced = trusted && p.claim_reproduced === true && (!HELD_OUT || p.held_out_ok === true);
  // A fix whose base cannot serve the configuration is compared with the last commit that served it. Where the
  // run knows none, "no slower" has nothing to be judged against: the fix's numbers are reported, as G2's score
  // is. A number that must come back (a performance problem) is its own measure, and is always judged.
  const unjudged = trusted && BEFORE_A_FIX[MODE] && claim === NO_SLOWER ? String(p.no_baseline || '').trim() : '';
  const ok = trusted && p.guards_ok === true && (!claim || reproduced || !!unjudged);
  const why = !p ? 'the performance engineer returned nothing'
    : notRun ? `not run: ${notRun}`
    : !trusted ? `not trusted: ${p.workload_unchanged !== true ? 'workload changed' : 'the run left the intended path'}; ${p.summary || ''}`
      : claim && p.claim_reproduced === true && HELD_OUT && p.held_out_ok !== true
        ? `the claim does not hold at the held-out operating point; ${p.summary || ''}`
        : unjudged ? `reported, not judged: no baseline (${unjudged}); ${p.summary || ''}`
          : (p.summary || '');
  note('Performance', ok ? 'pass' : 'fail', why);
  // What a trusted measurement showed to be worse, each check by its own name: the number on the task's client
  // (not where it had no baseline to be judged against), the held-out operating point, the guard workloads.
  const judged = !!claim && !unjudged;
  const failed = !trusted ? [] : [
    judged && p.claim_reproduced !== true && (claim === NO_SLOWER ? "on the task's client it is slower than the baseline beyond the noise band"
      : `on the task's client the number it must restore did not come back (${claim})`),
    judged && HELD_OUT && p.held_out_ok !== true && 'the result does not hold at the held-out operating point',
    p.guards_ok !== true && 'on a guard workload it is slower than the baseline beyond the noise band',
  ].filter(Boolean);
  return { ok, trusted, claimed: !!claim, reproduced, failed, summary: String((p && p.summary) || '').trim() };
}

// An independent review of the diff and its evidence. Requested changes come back as work packages:
// implemented, verified again (and measured again when the task measures), then reviewed again.
// `existing`: someone else's pull request is under verification (deliver). What the review asks for is added on
// top of it as the run's own, and a failure of the pull request found after that is still the pull request's.
async function reviewLoop(extraGates, perfClaim, runPerf, existing) {
  for (let round = 0; ; round++) {
    enter('Review');
    const rv = await call('reviewer', 'review', inputs({ round, extra_gates: extraGates || [], claim: claimNow(perfClaim, runPerf) }),
      REVIEW, `reviewer#${round}`, REVIEW_MODEL ? { model: REVIEW_MODEL } : undefined);
    if (!rv) {
      note('Review', 'fail', 'the reviewer returned nothing');
      return { ok: false, at: 'Review' };
    }
    if (rv.review_path) C.review_path = rv.review_path;
    const findings = rv.findings || [];
    const count = (s) => findings.filter((f) => f.severity === s).length;
    note('Review', rv.verdict, `${count('blocker')} blocker, ${count('major')} major, ${count('minor')} minor` +
      `${rv.summary ? `; ${rv.summary}` : ''}`);
    if (rv.verdict === 'approve') {
      if (count('blocker') === 0) return { ok: true };
      note('Review', 'fail', 'an approval with a blocker finding is not an approval');
      return { ok: false, at: 'Review' };
    }
    if (rv.verdict === 'blocked') return { ok: false, at: 'Review' };
    const wps = rv.work_packages || [];
    if (!wps.length || round >= MAX_REVIEW) {
      note('Review', 'fail', wps.length ? `review budget exhausted (max_review_rounds=${MAX_REVIEW})`
        : 'changes requested without work packages');
      return { ok: false, at: 'Review' };
    }
    const fix = await implementAll(wps, undefined, existing);
    if (!fix.ok) return { ok: false, at: 'Implement', ...(fix.theirs ? { theirs: true, reason: fix.reason } : {}) };
    const stop = await repaired(extraGates, perfClaim, runPerf, existing);
    if (stop) return stop;
  }
}

// After the fixes of a review or PR round: Kernel, Verify and Performance again, each ending with the
// stop check; what failed or stopped, or null.
async function repaired(extraGates, perfClaim, runPerf, existing) {
  const afterFix = stopAt('Implement');
  if (afterFix) return afterFix;
  const ks = await kernelStage(); // hand-offs a requested change raised
  if (ks.held) return { ok: false, at: 'Kernel' };
  const afterKernel = stopAt('Kernel');
  if (afterKernel) return afterKernel;
  const ver = await verifyLoop(extraGates, existing);
  // A failure the round attributes to someone else's pull request goes back as such: the caller answers it with
  // the comment and a fix of the run's own, not with a stop.
  if (!ver.ok) {
    return ver.stopped ? ver : { ok: false, at: ver.at || 'Verify', ...(ver.theirs ? { theirs: true, reason: ver.reason } : {}) };
  }
  const afterVerify = stopAt('Verify');
  if (afterVerify) return afterVerify;
  if (runPerf) {
    const perf = await measure(perfClaim, runPerf);
    if (!perf.ok) return { ok: false, at: 'Performance' };
    const afterPerf = stopAt('Performance');
    if (afterPerf) return perf.skipped ? stoppedUnmeasured() : afterPerf;
  }
  return null;
}

// A stop named for Performance still ends a run whose fix G5 does not measure: after Verify, the last phase it ran.
function stoppedUnmeasured() {
  note('Verify', 'stopped', `stop_after=Performance: G5 is ${NOT_MEASURED}, so the run stops after Verify`);
  return { ok: false, stopped: true, at: 'Verify' };
}

// A fix was verified against the commit the run began on, and main has moved since. Before a pull request is
// prepared, the fix's gate (the reproduction, the failing test) runs again on the latest main without the fix:
// where it no longer fails, there is nothing to propose, and the run ends as fixed on main. It is the verify
// engineer's to run: only its numbers, the test engineer's and the performance engineer's count (guardrails.md).
// Dropping a verified fix needs proof, so "passes" counts only with the commit it ran on, the runs it rests on,
// and the code under test taken from that commit's worktree: the framework, and for a failing test the test
// file, since a gate written for the task worktree can run the fixed tree and pass. Anything less prepares the
// pull request, and the run record says what the check showed.
// Returns { fixed: true } (no pull request), { stop: reason } (the check may still hold the GPUs), or {}.
// claim: the number a performance problem's fix must restore, which main has to reach as well.
// The check first records the image's packages, and the record is this invocation's: a retry of the task can
// reuse the run directory in another container, whose image an earlier record does not describe, and restoring
// from that one would put the old image's versions into the new one. The check and the call that cleans up
// after it are given the same path, which holds across the check's own retries and no further.
const RECHECK_ENV_ID = Date.now().toString(36);
async function recheckOnMain(extraGates, claim) {
  enter('PR');
  const label = 'verify_engineer:recheck';
  const envRecord = `${C.run_dir}/recheck_env.${RECHECK_ENV_ID}.txt`;
  // The check runs the fix's gate again: it has at least the time the run granted the reproduction (a Verify
  // round's grant is the verify engineer's own already; never past a timeout the user gave, under which nothing
  // is granted).
  const granted = GRANTED_MS['issue_triager:reproduce'] || 0;
  if (granted > timeoutFor('verify_engineer', 'recheck')) GRANTED_MS[label] = granted;
  // Like a Verify round, the call is one session: an answer that cannot be used goes to the next attempt, which
  // has a limit of its own, not to a second session under what is left of the first's.
  const rc = await call('verify_engineer', 'recheck',
    inputs({ extra_gates: extraGates, claim: claim || '', time_limit_min: minutes(timeoutFor('verify_engineer', 'recheck')),
      env_record: envRecord }),
    RECHECK, label, ONE_SESSION);
  const stopped = (why, left) => {
    note('PR', 'fail', why);
    leftRunning.push(left);
    return { stop: why };
  };
  const kept = `The fix is verified and on ${C.branch || 'its branch'}`;
  if (!rc) {
    // A call that timed out is not cancelled and may launch again: nothing else is started next to it. One that
    // ended without an answer may have left its servers: they are stopped and the GPUs checked before the PR
    // phase starts its own.
    if (TIMED_OUT_CALLS.has(label)) {
      return stopped('the check on the latest main timed out and may still be running on the GPUs: no pull request is prepared next to it. '
        + `${kept}; stop the check, then run the task again`, 'the check on the latest main timed out and may have left its servers running');
    }
    const gpus = await call('verify_engineer', 'gpus', inputs({ round: 'recheck', env_record: envRecord }), RECHECK_CLEANUP,
      'verify_engineer:gpus#recheck');
    // No answer, or one that does not say whether the image is as it was recorded: neither is a clean image.
    if (!gpus) {
      ATTENTION.push({ call: label, issue: 'returned no answer and may have left its servers running, or the image changed: stop them, and '
        + `compare the image's packages with ${envRecord}, before reusing its GPUs` });
      return stopped('the check on the latest main returned nothing, and what it left on the GPUs and in the image could not be stopped '
        + `or checked: no pull request is prepared next to it. ${kept}`, 'the check on the latest main may have left its servers running');
    }
    // The check installs nothing in place, and one that left no answer cannot say that it did not: the same call
    // compares the image's packages with the record the check wrote first, and puts back what differs. What it
    // could not put back leaves an image other than the one the fix was verified in: the pull request's checks
    // are not run in it.
    const changed = String(gpus.env_changed || '').trim();
    if (changed) {
      ATTENTION.push({ call: label, issue: `left the image's environment changed, and it could not be put back: ${changed}. `
        + 'Restore it before anything else runs in this image' });
      return stopped(`the check on the latest main returned nothing and left the image's environment changed (${changed}): no pull request `
        + `is prepared in an image other than the one the fix was verified in. ${kept}; restore the image, then run the task again`,
      `the check on the latest main left the image's environment changed: ${changed}`);
    }
    const inUse = String(gpus.in_use || '').trim();
    note('PR', 'recheck', 'the gate was not run again on the latest main: the verify engineer returned nothing; what it left was stopped'
      + `${inUse ? `, and another job uses a pinned GPU: ${inUse}` : ''}`);
    return {};
  }
  // What the check started and could not stop is still on the GPUs: the PR phase starts nothing next to it.
  const left = String(rc.left_running || '').trim();
  if (left) {
    ATTENTION.push({ call: label, issue: `could not stop what it started: ${left}. Stop it before reusing its GPUs` });
    return stopped(`the check on the latest main could not stop what it started (${left}): no pull request is prepared next to it. `
      + `${kept}; stop it, then run the task again`, `the check on the latest main left running: ${left}`);
  }
  const sha = String(rc.main || '').trim();
  const at = sha ? `main at ${sha}` : 'the latest main';
  const evidence = String(rc.evidence || '').trim();
  const shown = evidence ? `. ${evidence}` : '';
  // The whole answer goes to the report and the reply, which a note's 600 characters would cut.
  C.recheck = R.recheck = { on_main: rc.on_main, main: sha, main_import: String(rc.main_import || '').trim(),
    test_path: String(rc.test_path || '').trim(), fixed_by: String(rc.fixed_by || '').trim(), evidence };
  if (rc.on_main === 'passes') {
    const inTree = (p) => p.startsWith(`${C.run_dir}/recheck/`) && !/(^|\/)\.\.(\/|$)/.test(p);
    const imp = R.recheck.main_import;
    const test = R.recheck.test_path;
    const ownTest = (extraGates || []).some((g) => g.gate === 'failing_test');
    const lacks = [!sha && 'the commit of main it ran on', !evidence && 'the runs it rests on',
      !inTree(imp) && `the framework imported from the worktree of that commit (it was imported from ${imp || 'a path the check did not record'})`,
      ownTest && !inTree(test) && `the failing test collected from that worktree (it was collected from ${test || 'a path the check did not record'})`]
      .filter(Boolean);
    if (!lacks.length) {
      const by = R.recheck.fixed_by;
      if (by) C.fixed_by = R.fixed_by = by;
      note('PR', 'fixed_on_main', `${at} no longer fails without the fix${by ? `: fixed by ${by}` : ''}; no pull request is prepared${shown}`);
      return { fixed: true };
    }
    R.recheck.on_main = C.recheck.on_main = 'inconclusive';
    note('PR', 'recheck', `the check says ${at} passes without the fix, but not with what dropping a verified fix needs: `
      + `${lacks.join('; ')}. Not counted: the pull request is prepared${shown}`);
    return {};
  }
  note('PR', 'recheck', rc.on_main === 'fails' ? `${at} still fails without the fix${shown}`
    : `the check on ${at} decided nothing: the pull request is prepared${shown}`);
  return {};
}

// The PR engineer changes no code: the branch it hands over must be the tree Verify and Review passed.
// What it finds missing comes back as work packages.
async function preparePR(round) {
  if (PHASE !== 'PR') enter('PR'); // a fix's phase began with the check on the latest main
  const pr = await call('pr_engineer', 'pr', inputs({ round }), PR, `pr_engineer#${round}`);
  const leaks = (pr && pr.leak_scan_findings) || [];
  const wps = (pr && pr.work_packages) || [];
  const ok = !!pr && pr.lint_pass === true && pr.feature_off_final === true && pr.content_unchanged === true
    && !!pr.pr_body_path && Array.isArray(pr.leak_scan_findings) && leaks.length === 0 && pr.launch_checked === true
    && wps.length === 0;
  if (pr) {
    if (pr.branch) C.branch = pr.branch;
    C.pr_body_path = pr.pr_body_path || '';
    C.leak_scan_findings = leaks;
    C.pr_work_packages = wps;
    R.pr = { title: pr.title || '', branch: pr.branch, pr_body_path: pr.pr_body_path, push_command: pr.push_command || '',
      merges_cleanly: pr.merges_cleanly !== false, leak_scan_findings: leaks, work_packages: wps,
      // what the run verified was someone else's pull request: pr_body_path holds the comment for it
      ...((C.existing_prs || []).length ? { comment_for: C.existing_prs } : {}) };
  }
  note('PR', ok ? 'pass' : 'fail', !pr ? 'the PR engineer returned nothing'
    : `${pr.title || pr.branch}${pr.diff_stat ? ` (${pr.diff_stat})` : ''}`
      + `${pr.content_unchanged !== true ? '; the branch no longer matches what was verified' : ''}`
      + `${pr.merges_cleanly === false ? '; conflicts with main, reported in the PR body' : ''}`
      + `${leaks.length ? `; would publish ${leaks.length} local path(s), host name(s) or identities` : ''}`
      + `${pr.launch_checked === false ? '; the command the description gives failed' : ''}`
      + `${wps.length ? `; the branch still lacks ${wps.length} work package(s)` : ''}`);
  return { ok, wps: !pr || ok || pr.content_unchanged !== true ? [] : wps };
}

// Kernel hand-offs go to the selected back end. A gain comes back as a work package that the
// implementer integrates and the test engineer re-verifies; the later Verify and Performance gates
// judge it with everything else. A back end that fails or finds no gain never blocks the task:
// the functional kernel stays. Runs again after every fix loop, for hand-offs raised there and for a
// kernel handed back after it failed Verify (rejectKernels).
async function kernelStage() {
  const pending = R.handoffs.filter((h) => h.owner === 'kernel_workflow' && !h.status);
  if (!pending.length) return { integrated: 0 };
  if (KERNEL_BACKEND === 'none') {
    for (const h of pending) h.status = 'recorded';
    note('Kernel', 'recorded', `${pending.length} kernel hand-off(s) recorded (kernel_backend=none)`);
    return { integrated: 0 };
  }
  let integrated = 0;
  for (const h of pending) {
    if (PHASE !== 'Kernel') enter('Kernel');
    const pkg = await call('kernel_liaison', 'package', inputs({ handoff: h }), K_PACKAGE, `kernel_liaison:package:${h.id}`);
    if (!pkg) {
      h.status = 'failed';
      h.reason = 'no task package';
      continue;
    }
    const result = await call('kernel_liaison', 'run', inputs({ handoff: h, task_dir: pkg.task_dir }), K_RUN,
      `kernel_liaison:run:${h.id}`) || { error: 'the command back end did not run' };
    const res = await call('kernel_liaison', 'collect', inputs({ handoff: h, task_dir: pkg.task_dir, backend_result: result }),
      K_COLLECT, `kernel_liaison:collect:${h.id}`);
    h.status = res ? res.status : 'failed';
    h.result = res ? { speedup: res.speedup, evidence: res.evidence || '' } : result;
    if (res && res.status === 'improved' && res.integrate_wp) {
      h.status = 'not_integrated'; // what stays when a stop asked for now ends the run before Implement
      const r = await implementAll([res.integrate_wp]);
      // Not rolled back (a gate without a result, a call that timed out): the commit stays, so the run stops.
      if (r.held) {
        h.status = 'integration_held';
        h.commit = r.commit || '';
        // The hand-offs it had not reached are recorded, as with no back end: a later run takes them. Read
        // now, not from `pending`: the integration's own implementer can have raised one.
        const rest = R.handoffs.filter((p) => p.owner === 'kernel_workflow' && !p.status);
        for (const p of rest) p.status = 'recorded';
        note('Kernel', 'held', `${h.id}: ${r.reason}; its integration commit stays for a human, and the run stops`
          + `${rest.length ? `; ${rest.map((p) => p.id).join(', ')} recorded, not run` : ''}`);
        return { integrated, held: r.reason };
      }
      h.status = r.ok ? 'integrated' : 'integration_failed';
      if (r.ok) {
        integrated += 1;
        h.integrated_wp = res.integrate_wp.id;
        h.commit = (R.done.find((d) => d.wp === res.integrate_wp.id) || {}).commit || '';
      }
    }
  }
  note('Kernel', integrated ? 'integrated' : 'no_gain', pending.map((h) => `${h.id}:${h.status}`).join(', '));
  return { integrated };
}

// Implement -> Kernel -> Verify -> Performance -> PR, shared by every code-changing mode. `runPerf` says when
// Performance runs (measure()). `wps` may be empty only in perf mode when the plan is all kernel hand-offs.
// An existing fix PR is verified, not repaired. Where it does not pass (it does not apply, its own tests fail,
// the reproduction or the failing test still fails, its accuracy or its speed is worse than the base's), the run
// drafts the comment that says so for that pull request, takes it off the task branch, and goes on to a fix of
// its own, as if no pull request had been opened. The comment is written whatever comes of that fix.
// Returns EXISTING_FAILED for the caller to go on, or the finished run where it cannot: a call that timed out
// may still be at work on the branch, something the run started is not known to have stopped, the branch is
// not back at the task's base, or the run was asked to stop after this phase.
const EXISTING_FAILED = { existing_failed: true };
// Two names of one commit, a short one and a long one: at least the four characters git itself asks of a name.
const sameCommit = (a, b) => {
  const [short, long] = a.length <= b.length ? [a, b] : [b, a];
  return short.length >= 4 && long.toLowerCase().startsWith(short.toLowerCase());
};
async function existingFailed(prs, at, why) {
  note(at, 'existing_fix_failed', `${prs} did not pass verification: ${why}. A comment is drafted for it, and the run fixes the failure itself`);
  C.existing_pr_result = R.existing_pr_result = { prs, failed_at: at, why: String(why || '').slice(0, 1200), comment_path: '' };
  // What is on the branch from here on is the run's own: the PR phase writes no verification comment for it.
  C.existing_prs = [];
  delete C.existing_pr;
  const cm = await call('pr_engineer', 'comment', inputs({ failed_at: at, failure: why }), PR_COMMENT);
  const path = cm ? String(cm.comment_path || '').trim() : '';
  if (path) C.existing_pr_result.comment_path = path;
  else note(at, 'warning', `no comment was drafted for ${prs}: the PR engineer returned ${cm ? 'no path' : 'nothing'}; the run record has what failed`);
  // What the comment phase says besides the path is kept with the result, for the report and whoever posts the
  // comment: what the comment says, and what the leak scan found on the pull request's own branch, which a clean
  // comment does not clear.
  const summary = cm ? String(cm.summary || '').trim() : '';
  if (summary) C.existing_pr_result.comment_summary = summary.slice(0, 600);
  const found = cm ? String(cm.branch_findings || '').trim() : '';
  if (found) {
    C.existing_pr_result.branch_findings = found;
    note(at, 'warning', `the leak scan found on the branch of ${prs}, which the comment for it does not clear: ${found}`);
  }
  // A call that timed out is not cancelled: the rollback of the package that failed, a gate or the comment itself
  // may still be at work in this worktree or on these GPUs. A second rollback next to it could undo the fix that
  // follows, or be undone by it: nothing more is started, and a human stops what is left.
  const live = [...TIMED_OUT_CALLS].map((c) => `${c} timed out and may still be running`).concat(leftRunning);
  if (live.length) {
    note(at, 'fail', `${prs} is not taken off the task branch, and no fix of the run's own is started next to what may still be `
      + `running: ${live.join('; ')}`);
    return finish('blocked', at);
  }
  const rb = await call('implementer', 'rollback', inputs({ work_package: { id: 'ALL', goal: `take ${prs} off the task branch`, test: '' },
    reason: `${prs} did not pass verification: ${why}` }), ROLLBACK, 'implementer:rollback:existing');
  if (!rb || rb.clean !== true) {
    note(at, 'fail', `${prs} could not be taken off the task branch${rolledBack(rb, 'ALL')}: the run's own fix is not started on top of it`);
    return finish('blocked', at);
  }
  // A clean worktree is not yet the task's base: the run's own fix starts only on the commit Setup made the
  // branch on. A rollback that stopped elsewhere, or a base Setup did not return, leaves that unconfirmed.
  const base = String(C.base_commit || '').trim();
  const target = String(rb.reset_to || '').trim();
  if (!sameCommit(target, base)) {
    R.attention.push({ wp: 'ALL', worktree: C.worktree, issue: `the rollback of ${prs} left the task branch at ${target || 'a commit it did not name'}, `
      + `and the task's base is ${base || 'not known (Setup returned no base_commit)'}: check the branch before anything is built on it` });
    note(at, 'fail', `${prs} was rolled back to ${target || 'a commit the rollback did not name'}, not to the task's base (${
      base || 'which Setup did not return'}): the run's own fix is not started there`);
    return finish('blocked', at);
  }
  // Nothing of the pull request is left: its package is not a verified one, and what it handed off is gone with it.
  // Nor is what a PR phase prepared from that branch the run's output any more: a run that ends without a fix of
  // its own reports no pull request.
  R.done.length = 0;
  for (let i = R.handoffs.length - 1; i >= 0; i--) if (R.handoffs[i].source === 'implement') R.handoffs.splice(i, 1);
  delete R.pr;
  Object.assign(C, { pr_body_path: '', pr_work_packages: [], leak_scan_findings: [] });
  // A stop named for the phase the pull request failed in holds: the comment is drafted and the branch is back
  // at the base, and no fix of the run's own starts past the phase the operator named.
  if (stopHere(at)) {
    note(at, 'stopped', `stop_after=${at}: ${prs} did not pass, its comment is drafted, and the run's own fix is not started`);
    return finish('stopped', at);
  }
  return EXISTING_FAILED;
}

// `existing`: the pull requests the work packages apply, when what is delivered is the verification of someone
// else's fix (see existingFailed).
async function deliver(wps, extraGates, perfClaim, runPerf, existing) {
  if (wps.length) {
    const impl = await implementAll(wps, existing);
    // Only what is the pull request's sends the run on to a fix of its own: it no longer applies, or a gate it
    // failed. A package that is held (a call timed out, a gate without a result or that could not stop what it
    // started) may still be running, and one that ended for another reason proves nothing against it: a human decides.
    if (!impl.ok) return existing && impl.theirs && !impl.held ? existingFailed(existing, 'Implement', impl.reason) : finish('blocked', 'Implement');
  }
  if (stopHere('Implement')) return finish('stopped', 'Implement');
  const ks = await kernelStage();
  if (ks.held) return finish('blocked', 'Kernel');
  if (!wps.length && ks.integrated === 0) return finish('no_gain', 'Kernel');
  if (stopHere('Kernel')) return finish('stopped', 'Kernel');
  return fromVerify(extraGates, perfClaim, runPerf, existing);
}

// Verify -> Performance -> Review -> PR: the rest of deliver(), where a run resumed from Verify starts.
async function fromVerify(extraGates, perfClaim, runPerf, existing) {
  // A round that ends on a failure of someone else's pull request (theirs) is answered with the comment and a
  // fix of the run's own; any other ends the run where it stopped.
  const failed = (r, at) => (existing && r.theirs ? existingFailed(existing, r.at || at, r.reason) : ended(r, at));
  const ver = await verifyLoop(extraGates, existing);
  if (!ver.ok) return failed(ver, 'Verify');
  if (stopHere('Verify')) return finish('stopped', 'Verify');

  if (runPerf) {
    const perf = await measure(perfClaim, runPerf);
    if (!perf.ok) {
      if (perf.trusted && perf.claimed && !perf.reproduced && MODE === 'perf') {
        // A performance change without a measured win is dropped (guardrails.md).
        const rb = await call('implementer', 'rollback', inputs({ work_package: { id: 'ALL', goal: 'drop the change', test: '' },
          reason: 'no measured win' }), ROLLBACK, 'implementer:rollback:ALL');
        note('Performance', 'dropped', `no measured win${rolledBack(rb, 'ALL')}`);
        return finish('dropped', 'Performance');
      }
      // Measured, and slower than the base, short of the number it must restore, or slower on a guard workload:
      // for someone else's fix that is a result to report, not a cost for a human to accept. The reason names
      // every check that failed and no other: the comment for the pull request is written from it. A
      // measurement that was not trusted decides nothing, and one that had no baseline judged no number.
      if (existing && perf.trusted && perf.failed.length) {
        return existingFailed(existing, 'Performance', `${perf.failed.join('; ')}${perf.summary ? ` (${perf.summary})` : ''}`);
      }
      return finish('blocked', 'Performance');
    }
    if (stopHere('Performance')) return perf.skipped ? ended(stoppedUnmeasured()) : finish('stopped', 'Performance');
  }

  const rev = await reviewLoop(extraGates, perfClaim, runPerf, existing);
  if (!rev.ok) return failed(rev, rev.at);
  if (stopHere('Review')) return finish('stopped', 'Review');

  if (BEFORE_A_FIX[MODE] && (extraGates || []).length) {
    const rc = await recheckOnMain(extraGates, runPerf === true ? perfClaim : '');
    if (rc.fixed) return finish('fixed_on_main', 'PR');
    if (rc.stop) return finish('blocked', 'PR');
  }

  // What the PR engineer finds missing goes back through Implement, Verify and Review, once.
  for (let round = 0; ; round++) {
    const pr = await preparePR(round);
    if (pr.ok) return finish('ready_for_review', 'PR');
    if (!pr.wps.length || round >= 1) return finish('blocked', 'PR');
    const fix = await implementAll(pr.wps, undefined, existing);
    if (!fix.ok) return fix.theirs ? failed({ theirs: true, reason: fix.reason }, 'Implement') : finish('blocked', 'Implement');
    const stop = await repaired(extraGates, perfClaim, runPerf, existing);
    if (stop) return failed(stop, stop.at);
    const reviewed = await reviewLoop(extraGates, perfClaim, runPerf, existing);
    if (!reviewed.ok) return failed(reviewed, reviewed.at);
    if (stopHere('Review')) return finish('stopped', 'Review');
  }
}

// resume_from=verify: Verify, and the route after it, again on a run directory whose Verify ended without
// a result. The director restores what the run had; a branch that moved since its last Verify round
// started, a task that would measure otherwise, or anything of the run's that its directory no longer
// records stops the run before anything is measured. So does a directory whose run_state.json does not say
// that the run's Verify ended so (runState): the run had its result there, or never got that far.
async function resumeVerify(claimOf) {
  // The run this one resumes passed every stop before Verify: one named for them now never holds.
  for (const p of STOP_PHASES[MODE].slice(0, STOP_PHASES[MODE].indexOf('Verify'))) STOPS_PASSED.add(p.toLowerCase());
  const rs = await call('director', 'resume', inputs({ task_def: R.task_def }), RESUMED);
  const recorded = !!rs && Array.isArray(rs.verified_work_packages);
  const listed = recorded ? rs.verified_work_packages : [];
  const done = listed.filter((d) => d && d.wp && d.commit);
  // None left is a state only a plan of kernel hand-offs reaches, its integration reverted.
  const noneLeft = recorded && !rs.verified_work_packages.length && MODE === 'perf'
    && Array.isArray(rs.handoffs) && rs.handoffs.some((h) => h && h.owner === 'kernel_workflow');
  const saved = rs && rs.task_definition && typeof rs.task_definition === 'object' ? rs.task_definition : null;
  const changed = saved ? MEASURED.filter((k) => canon(saved[k], k) !== canon(GIVEN[k], k)) : [];
  // Every run has a task, which Intake asks for and Setup records: a run.json without it lost it.
  const untasked = !!saved && !(typeof saved.task === 'string' ? saved.task.trim() : saved.task);
  const restored = rs ? String(rs.perf_claim || '').trim() : '';
  const lost = rs ? ['known_issues', 'handoffs'].filter((k) => !Array.isArray(rs[k])) : [];
  // A hand-off is held to what the report was given, as a package is: it has its id, and an integrated one the
  // package and the commit that integrated it, by which a kernel that fails Verify is reverted (without the
  // commit the rollback would reset the branch instead). One without them is one the file lost, not one to
  // leave out: the result and the next report would no longer have it.
  const whole = (h) => !!h && filled(h.id) && (h.status !== 'integrated' || (filled(h.integrated_wp) && filled(h.commit)));
  const partial = !!rs && Array.isArray(rs.handoffs) && !rs.handoffs.every(whole);
  // What the run's report wrote down of its state (runState), null where the file is lost.
  const state = rs && rs.run_state && typeof rs.run_state === 'object' && !Array.isArray(rs.run_state) ? rs.run_state : null;
  // The task and the goal are the run's own from here on, before anything stops the resume: what is reported and
  // returned of a resume that is turned down is about its run as well (asItsRun). A run.json that lost its task
  // has none to go on with, and the resume stops below.
  const own = saved && !untasked ? asItsRun(saved) : [];
  const why = !rs ? ['the director restored nothing from the run directory'] : [
    rs.head_ok !== true && `the branch is no longer the commit the run's last Verify round ran on${rs.head ? ` (its head: ${rs.head})` : ''}; `
      + `a changed branch is verified in a run of its own${rs.notes ? `; ${rs.notes}` : ''}`,
    // G2 holds a round's scores to the commit the branch is at (g2Unsound). This run's Implement did not run, so
    // it has that commit from here or from nowhere, and an accepted round would stop at Verify for it.
    rs.head_ok === true && !String(rs.head || '').trim() && 'the resume does not name the commit the task branch is at (head): a Verify '
      + 'round\'s scores are held to that commit, and a run that implemented nothing itself has it from nowhere else',
    !saved && 'the run directory records no task definition (run.json)',
    untasked && 'run.json records no task: the one this run was given would stand in for the run\'s, which its spec and its design, '
      + 'or its analysis, are about',
    changed.length && `this run would measure otherwise than the one it resumes (${changed.join(', ')} not as its run.json has them); `
      + 'a changed task is verified in a run of its own',
    // A package without its name or its commit is one the run directory lost, not one to leave out: Verify and
    // Review would be given fewer packages than the run verified.
    !done.length && !noneLeft ? 'the run directory records no verified work package'
      : done.length < listed.length && 'the run directory records a verified work package without its name or its commit: '
        + 'the packages Verify and Review are given would not be all the run verified',
    ...(MODE === 'feature' ? [['spec_path', 'feature_spec.md, whose acceptance matrix Verify measures'],
      ['design_path', 'design.md, whose test plan Verify runs']]
      : MODE === 'perf' ? [['analysis_path', 'perf_analysis.md, whose plan names the gates Verify runs and whose path check '
        + 'Performance holds both arms to']] : [])
      .map(([k, what]) => !String(rs[k] || '').trim() && `the run directory records no ${what}`),
    rs.perf_required === true && !restored && 'the run was to measure a claim its run directory does not record',
    // Read as no cost, a cost the user stated would be judged on InferPilot's client as no slowdown at all.
    MODE === 'feature' && restored && typeof rs.perf_cost !== 'boolean' && 'the run directory does not record whether the claim is a cost '
      + 'the user stated (the row under the claim in feature_spec.md): taken for a gain, a cost would be held to a stricter claim than the run had',
    lost.length && `the run directory has no readable ${lost.map((k) => `${k}.json`).join(' or ')}: what Verify judges by `
      + 'and what a kernel regression reverts would be lost',
    partial && 'handoffs.json holds a hand-off without its id, or an integrated one without the package or the commit that integrated it: '
      + 'left out, the hand-off would be lost, and without that commit a kernel that fails Verify would not be reverted',
    !state && 'the run directory has no readable run_state.json: whether the run\'s Verify ended without a result is not known, '
      + 'and only such a run is resumed there',
    // Only a run whose Verify ended without a result is resumed there, and the report of such a run alone says
    // so (runState). One that stopped before Verify has every record above and its Kernel phase still ahead, which
    // the resumed route would skip; one whose Verify had a result has nothing to run again on the same commit.
    !!state && state.verify_unfinished !== true && 'run_state.json does not say that the run\'s Verify ended without a result '
      + '(verify_unfinished): a run whose Verify had a result, or that never reached Verify, is not resumed there, and the task '
      + 'is run again from its start',
    // An agent of the run may still be at work where nothing shows it (unseenCalls): Setup's list has nothing of
    // a run that tagged none of its processes, ended or not.
    !!state && state.verify_unfinished === true && !!unseenCalls(state) && `run_state.json ${unseenCalls(state)}, and the run's `
      + 'processes carry no runner\'s tag (run_tagged): a call that timed out is not cancelled, and without the tag nothing shows '
      + 'whether its agent has ended, so the run is not resumed from Verify: once the session that ran it has ended, the task is '
      + 'run again from its start',
  ].filter(Boolean);
  if (why.length) {
    note('Setup', 'fail', `resume_from verify: ${why.join('; ')}`);
    return finish('blocked', 'Setup');
  }
  R.done = done;
  branchTip = String(rs.head).trim(); // where the branch is: a round's scores are of this commit, or of none
  R.known_issues.push(...rs.known_issues);
  R.handoffs.push(...rs.handoffs);
  Object.assign(C, pick(rs, ['spec_path', 'design_path', 'analysis_path']));
  // The task and the goal are the run's own (asItsRun, above), and the result names them as well: the task
  // definition it returns is the one the run worked on.
  note('Setup', 'resumed', `Verify again on ${rs.head || 'the verified commit'}: `
    + `${done.map((d) => d.wp).join(', ') || 'no work package left, its kernel integration reverted'}`
    + `${own.length ? `; the ${own.join(' and the ')} it was given ${own.length > 1 ? 'are' : 'is'} not the run's, which `
      + `${own.length > 1 ? 'stay' : 'stays'} as run.json has ${own.length > 1 ? 'them' : 'it'}`
      + `${own.includes('goal') && !C.goal ? ' (no goal)' : ''}` : ''}`);
  if (MODE === 'feature' && rs.design_auto_approved === true) {
    note('Design', 'auto_approved', 'restored from the run this one resumes: no human approved its design');
  }
  // The claim is read as the first run read it. A feature's as its Spec did: a cost the user stated stays the
  // claim on InferPilot's client.
  const claim = claimOf(restored, rs.perf_cost);
  logRoute(routeOf());
  return fromVerify([], claim, true);
}

// ---------------------------------------------------------------------------
// Modes
// ---------------------------------------------------------------------------
async function runFeature() {
  const early = await start(true);
  if (early) return early;
  // Spec's fallback client, which the user took for the source's scenarios: under exp_root, or in the run
  // directory this run reuses, wherever exp_root is now.
  const inRun = (root) => !!root && C.client_script.startsWith(`${String(root).replace(/\/+$/, '')}/`);
  const fallback = (inRun(EXP_ROOT) || inRun(C.run_dir)) && /\/scripts\/fallback_client\.\w+$/.test(C.client_script);
  // InferPilot's client, that fallback or its template taken at Intake for the task's workload, need not
  // reproduce the source's numbers: the source's gain is never the claim on it. A cost the user stated (cost) is
  // no number of the source's, and stays the claim there. Every feature is judged all the same
  // (validation_doctrine.md, G5 for a feature): where neither is claimed, G5 shows that it is no slower.
  const ours = fallback || isTemplate(A.client_script);
  const claimOf = (c, cost) => (ours && cost !== true ? '' : String(c || '').trim()) || NO_SLOWER;
  if (RESUME === 'verify') return resumeVerify(claimOf);

  // Resume after a human approved design.md (a run that stopped at Design).
  if (RESUME === 'implement') {
    C.spec_path = String(A.spec_path || `${C.run_dir}/feature_spec.md`);
    C.design_path = String(A.design_path || `${C.run_dir}/design.md`);
    // The run this one resumes passed these stops: one named for them now never holds.
    for (const p of ['spec', 'recon', 'design']) STOPS_PASSED.add(p);
    enter('Design');
    const approved = await call('architect', 'design', inputs({ approved_design: true }), APPROVED_DESIGN);
    // What a human approved is what the run verifies. A spec or a test plan approved before long context and
    // stability became one test has criteria the run no longer verifies (G3 as the task's long-context test, a
    // row for G4): Verify would run another test as G3 than the one approved, and no G4 at all. The run does not
    // implement against them: it stops for a human to bring them to the gates as they are and approve them again.
    const legacy = ((approved && approved.legacy_gates) || []).map((g) => String(g || '').trim()).filter(Boolean);
    if (legacy.length) {
      // The rows are kept whole in the result and for the report: a note keeps 600 characters, and the rows of a
      // spec are long. So the note says what a human does first, and names the files and the rows after it.
      C.legacy_gates = R.legacy_gates = legacy;
      note('Design', 'fail', 'the approved design has criteria for gates the run no longer has: long context and stability are one test '
        + 'now, G3, the workload stress test, which stress turns on, and there is no G4. Bring the criteria of the spec and the test '
        + `plan of the design to the gates as they are, approve them again, and resume. The spec: ${C.spec_path}; the design: `
        + `${C.design_path}. The rows (legacy_gates has them whole): ${legacy.join('; ')}`);
      return finish('blocked', 'Design');
    }
    if (!approved || approved.gate_ok !== true || !(approved.work_packages || []).length) {
      note('Design', 'fail', approved ? (approved.summary || 'approved design has no usable work packages') : 'no design');
      return finish('blocked', 'Design');
    }
    // What a human approved is what the run verifies, G3 too. With G3 a criterion of what was approved, in the
    // spec or in the test plan of the design, and stress off in this run (the field dropped from the resumed
    // call, an Intake that read the request another way, criteria brought over from the two gates beside an
    // answer that the gate is off), Verify would leave the approved test out and report it as not asked. That is
    // not the run's to choose: it stops, for a human to turn stress on, or to approve the two without the test.
    // The other way round the user's word decides, as it does everywhere: stress is on, so G3 runs (Verify takes
    // no round without its result), and the phase says that neither has a criterion for it.
    const criterion = approved.g3_criterion === true;
    if (criterion && !STRESS) {
      note('Design', 'fail', 'the approved design has G3, the workload stress test, as a criterion, in its spec or in its test plan, and '
        + 'stress is off in this run: Verify would not run the test, and would report it as not asked. Run again with stress: true, or '
        + `bring the rows of G3 to "not run: not asked" and approve them again: ${C.spec_path}, ${C.design_path}`);
      return finish('blocked', 'Design');
    }
    note('Design', 'approved', `${approved.work_packages.length} work package(s) from the approved design`
      + (STRESS && !criterion ? '; stress is on, and neither the approved spec nor the test plan has a criterion for G3: the test runs '
        + 'on the word of this run, and is judged as validation_doctrine.md has it' : ''));
    return deliver(approved.work_packages, [], claimOf(approved.perf_claim, approved.perf_cost), true);
  }

  enter('Spec');
  const spec = await call('director', 'spec', inputs(), SPEC);
  if (!spec || spec.gates_measurable !== true) {
    note('Spec', 'fail', spec ? (spec.notes || 'acceptance criteria not measurable') : 'no spec');
    return finish('blocked', 'Spec');
  }
  C.spec_path = spec.spec_path;
  // Only the fallback runs the source's scenarios; the template taken at Intake runs the task's workload.
  if (!fallback && String(spec.workload_gap || '').trim()) return askWorkload(spec);
  note('Spec', 'pass', `${spec.spec_path}${spec.skill ? `; skill ${spec.skill}` : ''}`);
  if (stopHere('Spec')) return finish('stopped', 'Spec');

  enter('Recon');
  const recon = await call('analyst', 'recon', inputs(), RECON);
  if (!recon || (recon.unmapped || []).length > 0) {
    note('Recon', 'fail', recon ? `unmapped: ${(recon.unmapped || []).join(', ')}` : 'no recon');
    return finish('blocked', 'Recon');
  }
  C.design_path = recon.design_path;
  C.level = recon.level;
  C.gap_type = recon.gap_type || '';
  note('Recon', 'pass', `${recon.gap_type || ''} ${recon.level}; ${recon.summary || ''}`);
  if (stopHere('Recon')) return finish('stopped', 'Recon');

  enter('Design');
  const design = await call('architect', 'design', inputs(), DESIGN);
  if (!design || design.gate_ok !== true || !(design.work_packages || []).length) {
    note('Design', 'fail', design ? (design.summary || 'design gate not met') : 'no design');
    return finish('blocked', 'Design');
  }
  if (design.design_path) C.design_path = design.design_path;
  note('Design', 'pass', `${design.work_packages.length} work package(s)${design.summary ? `; ${design.summary}` : ''}`);
  // L3 work, or a design the architect flags, goes on as approved and the report says no human did;
  // auto_approve_design=false makes it wait for a human. stop_after "Design" stops either way.
  const review = design.needs_human_review === true || recon.level === 'L3';
  if (stopHere('Design') || (review && !AUTO_APPROVE_DESIGN)) {
    return finish(stopHere('Design') ? 'stopped' : 'awaiting_design_review', 'Design');
  }
  if (review) {
    note('Design', 'auto_approved', `auto_approve_design: ${recon.level === 'L3' ? 'L3 work' : 'the architect asked for a human review'}`
      + ` that no human gave; ${C.design_path} goes to the PR's reviewer${design.summary ? `; ${design.summary}` : ''}`);
  }

  return deliver(design.work_packages, [], claimOf(spec.perf_claim, spec.perf_cost), true);
}

// An issue as a duplicate names it: `#<n>`, `<owner>/<repo>#<n>`, or its URL, which becomes the second form.
// Anything else ("unknown", "#n") names no issue to follow, and is ''.
function issueRef(v) {
  const s = String(v || '').trim();
  const url = /^https?:\/\/[^\s/]+\/([\w.-]+\/[\w.-]+)\/issues\/(\d+)\/?$/.exec(s);
  if (url) return `${url[1]}#${url[2]}`;
  return /^(?:[\w.-]+\/[\w.-]+)?#\d+$/.test(s) ? s : '';
}

async function runIssue() {
  const early = await start(false);
  if (early) return early;

  enter('Triage');
  const tri = await call('issue_triager', 'triage', inputs(), TRIAGE);
  if (!tri) {
    note('Triage', 'fail', 'no triage');
    return finish('blocked', 'Triage');
  }
  Object.assign(C, { triage_path: tri.triage_path, reply_draft_path: tri.reply_draft_path || '', priority: tri.priority });
  R.priority = tri.priority;
  // A duplicate ends here, before the Reply phase: without the issue it duplicates, or without the draft written
  // at Triage, the run would end with no answer and no issue to follow.
  const duplicateOf = tri.action === 'duplicate' ? issueRef(tri.duplicate_of) : '';
  if (tri.action === 'duplicate' && (!duplicateOf || !String(tri.reply_draft_path || '').trim())) {
    note('Triage', 'fail', `a duplicate without ${duplicateOf ? 'a reply draft' : `the issue it duplicates (duplicate_of: #<n>, not `
      + `${JSON.stringify(tri.duplicate_of || '')})`}: ${tri.reason || ''}`);
    return finish('blocked', 'Triage');
  }
  if (duplicateOf) R.duplicate_of = duplicateOf;
  // A report with several problems is several tasks: the ones this run does not take are offered as runs of
  // their own (next.start), each on this run's definition with the issue and the problem's name as its task.
  const others = (tri.other_problems || []).filter((p) => p && String(p.problem || '').trim())
    .map((p) => ({ problem: String(p.problem).trim(), task: String(p.task || '').trim(), priority: String(p.priority || '').trim(),
      model: String(p.model || '').trim() }));
  if (others.length) R.other_problems = others;
  note('Triage', tri.action, `${tri.priority} ${tri.category || ''}: ${duplicateOf ? `duplicate of ${duplicateOf}; ` : ''}${tri.reason || ''}`);
  // What ends at Triage with a reply and no reproduction: a report that cannot be run as written, a cause outside
  // AMD code, a feature request, and a report of a failure that another open issue already has.
  if (['needs_info', 'not_amd', 'plan', 'duplicate'].includes(tri.action)) return finish('triaged', 'Triage');
  if (stopHere('Triage')) return finish('stopped', 'Triage');
  // The problem this run takes is on another model or launch configuration than the task's own: reproduced and
  // measured on the task's, it would show nothing. The run stops before Reproduce and asks for that problem's,
  // with a model of its own or without: a task that stops before its fix needs no model, and can still pin two
  // GPUs for a problem at TP8.
  const elsewhere = String(tri.model_mismatch || '').trim();
  // What the task pins besides a model. A task without a model has no model to be asked for (a reproduction that
  // serves none, a distributed test): it is asked for the inputs that do not fit, each of them. One that pins
  // nothing was set up by Setup alone, before the run knew which problem it takes: the GPUs Setup chose are the
  // run's all the same, and Reproduce may use no others, so the run stops there too and asks for them.
  const pinned = MEASURED_WITH.filter((k) => !['model_path', 'text_model'].includes(k) && A[k]); // a word pins nothing
  if (elsewhere) {
    R.model_mismatch = elsewhere;
    const why = C.model_path
      ? `the problem this run takes is on ${elsewhere}, and the task's model is ${C.model_path}: G2 and G5 measure on what the run is set up with`
      : pinned.length ? `the problem this run takes is on ${elsewhere}, and the task is set up for another configuration (its ${
        pinned.join(', ')}): reproduced on that, the problem would not show`
        : `the problem this run takes is on ${elsewhere}, and Setup set the run up before it was known (GPUs ${C.gpu_ids}): reproduced `
          + 'on that, the problem would not show';
    note('Triage', 'needs_input', why);
    // The value as the task gave it: a workload or a harness can be an object.
    const given = (k) => JSON.stringify((typeof A[k] === 'string' ? A[k] : JSON.stringify(A[k])).slice(0, 120));
    R.questions = C.model_path
      ? [{ field: 'model_path', question: `Which model on this machine is ${elsewhere} (local path)? The task's scripts, `
        + 'workload and GPUs are set up again for it.', why }]
      : pinned.length ? pinned.map((k) => ({ field: k, question: `The task's ${k} (${given(k)}) is another `
        + `configuration's. What should it be for ${elsewhere}? Leave it out to have the run set it up itself.`, why }))
        : [{ field: 'gpu_ids', question: `Which GPUs should the run use for ${elsewhere} (HIP numbers)? Setup chose ${C.gpu_ids} `
          + 'before the run knew which problem it takes. Leave it out to have Setup choose again for that configuration.', why }];
    return finish('needs_input', 'Triage');
  }

  // An open pull request that fixes the problem is verified in place of a fix of the run's own (push_existing_pr).
  // That runs its author's code on this machine, so the run applies one only on the user's word, as for a CI
  // failure (existingFix): the task names it (apply_prs) or says none. A run that can reach the fix without that
  // word is asked here, before the reproduction: asked after it, the answer would cost the reproduction again.
  // One that stops before its fix applies nothing, and is not asked. A pull request the task names is looked up
  // whatever the triage decided (named_prs): the word is for that pull request, and the record says what became of it.
  const worded = namedPrs();
  const theirs = tri.action === 'push_existing_pr' || worded.said.length || worded.read.length ? existingFix(tri.existing_prs, false) : null;
  const askWhich = (at) => {
    note(at, 'needs_input', `${theirs.ask.who}: ${saidOf(theirs.ask.candidates, 'problem', 'triage')}. Verifying it runs its code on this machine: `
      + 'the run applies it only on the user\'s word');
    R.questions = [theirs.ask.question];
    return finish('needs_input', at);
  };
  const stopAt = liveStopAfter();
  if (theirs && theirs.ask && stopAt !== 'now' && !BEFORE_A_FIX.issue.includes(stopAt)) return askWhich('Triage');
  // The priority a problem has without a usable fix PR: a default-configuration failure was P1 only because one
  // was open (issue_triage.md §2), and only a P0 gets a workaround here for a defect that is a component's. The
  // triage's priority holds while a pull request it lists as a fix is open and has not failed this run's
  // verification: another candidate of this repository, which this run did not verify, or one of another
  // repository (a component's), which the run cannot apply. A pull request the task names that the triage does
  // not find to fix the problem (fixes: false) is no such fix. The run takes the other priority where none is
  // left: none was open after all, or the one it verified did not pass and no other is open. One the user
  // declines is still open, and keeps the triage's.
  const withoutUsablePr = (before) => {
    const without = String(tri.priority_without_pr || '').trim();
    if (!without || without === C.priority) return;
    // The pull request the run verified is not among these, however often the triage listed it (existingFix
    // keeps one entry for one pull request).
    if ([...theirs.others, ...theirs.foreign].some((p) => p.state === 'open' && p.fixes)) return;
    note('Triage', 'priority', `${C.priority} while ${before}, ${without} without a usable one: the run goes on as ${without}`);
    C.priority = R.priority = without;
  };

  // Every path that changes code first reproduces on main: the reproduction is the issue_repro gate,
  // also for an existing fix PR.
  enter('Reproduce');
  const expectFixed = tri.action === 'close_fixed';
  // A soak or an arm that would not fit returns early with needs_min; the call with more time gets that
  // answer and goes on from the ledger. Once it has reproduced, nothing is left to need time for.
  const t = await callWithTime({
    role: 'issue_triager', sub: 'reproduce', grantKey: 'issue_triager:reproduce', what: 'the reproduction',
    label: 'issue_triager:reproduce', schema: REPRO, schemaAgain: REPRO_MORE,
    ins: (limit, earlier) => inputs({ expect_fixed: expectFixed, time_limit_min: limit, ...(earlier ? { earlier_answer: earlier } : {}) }),
    needs: (r) => (r.reproduced === true ? 0 : r.needs_min),
  });
  // Each answer is a phase entry of its own (a summary keeps 600 characters), so the arms a call ran stay
  // in the result whatever the next one returns, also when the run stops here.
  const arms = (a) => note('Reproduce', a.reproduced_on_reporter === true ? 'reproduced_on_reporter' : 'partial', a.evidence);
  if (t.needs || !t.r) {
    const partial = [t.earlier, t.r].filter(Boolean);
    C.repro_cmd = partial.map((a) => String(a.repro_cmd || '').trim()).reverse().find(Boolean) || '';
    for (const a of partial) arms(a);
    note('Reproduce', 'fail', t.needs ? `the reproduction needs ${t.needs} min; its limit is ${t.limit} min (${t.short})`
      : t.earlier ? 'no reproduction result from the call with more time' : 'no reproduction result');
    return finish('blocked', 'Reproduce');
  }
  if (t.earlier) arms(t.earlier);
  // The answer is for the whole reproduction: what the call with more time leaves out (the reporter's arm
  // it did not run again) is the earlier call's. An intermittent bug the reporter's code showed once has
  // shown, even if a later arm there passed.
  const onReporter = t.earlier ? [t.earlier.reproduced_on_reporter, t.r.reproduced_on_reporter] : [];
  const rep = t.earlier ? {
    ...t.r,
    reproduced_on_reporter: onReporter.includes(true) ? true : onReporter.find((v) => typeof v === 'boolean'),
    repro_cmd: String(t.r.repro_cmd || '').trim() || t.earlier.repro_cmd,
    perf_claim: String(t.r.perf_claim || '').trim() || t.earlier.perf_claim,
  } : t.r;
  const reproCmd = String(rep.repro_cmd || '').trim();
  if (rep.reproduced && !reproCmd) {
    note('Reproduce', 'fail', 'reproduced without a repro_cmd; the issue_repro gate needs one');
    return finish('blocked', 'Reproduce');
  }
  C.repro_cmd = reproCmd;
  // The reporter's code fails where main passes: fixed in between, which "not reproduced" would hide.
  const onReporterOnly = !rep.reproduced && rep.reproduced_on_reporter === true;
  note('Reproduce', rep.reproduced ? 'reproduced' : onReporterOnly ? 'reproduced_on_reporter' : 'not_reproduced',
    rep.evidence);
  if (!rep.reproduced) {
    if (!onReporterOnly || !BISECT_FIXED || stopHere('Reproduce')) {
      return finish(expectFixed || onReporterOnly ? 'fixed_on_main' : 'not_reproduced', 'Reproduce');
    }
    enter('Bisect');
    const bf = reproCmd ? await call('ci_guardian', 'bisect_fix', inputs(), BISECT_FIX) : null;
    const fix = bf && bf.confirmed === true ? String(bf.fix_commit || '').trim() : '';
    if (fix) {
      C.fixed_by = R.fixed_by = fix;
      note('Bisect', 'pass', `fixed by ${fix}${bf.evidence ? `: ${bf.evidence}` : ''}`);
    } else {
      note('Bisect', 'fail', !reproCmd ? 'no repro_cmd to bisect with'
        : bf ? `fix ${bf.fix_commit || '?'} not confirmed` : 'no bisect result');
    }
    return finish('fixed_on_main', 'Bisect');
  }
  // A performance issue is fixed when the reported number comes back; the reproduction states it, and G5
  // measures it whatever the fix changes. Any other fix is measured when it changes code the server runs, and
  // is no slower than the base (validation_doctrine.md, G5 for a fix).
  const perfIssue = tri.category === 'performance';
  const issueClaim = perfIssue ? String(rep.perf_claim || '').trim() : NO_SLOWER;
  const runPerf = perfIssue ? true : 'fix';
  if (perfIssue && !issueClaim) {
    note('Reproduce', 'fail', 'a performance issue reproduced without a perf_claim: the number the fix must restore');
    return finish('blocked', 'Reproduce');
  }
  if (stopHere('Reproduce')) return finish('stopped', 'Reproduce');

  const gates = [{ gate: 'issue_repro', cmd: reproCmd, expect: 'fixed' }];
  if (theirs) {
    if (theirs.foreign.length) {
      note('Reproduce', 'existing_fix', `${theirs.foreign.map((p) => p.pr).join(', ')}: named as a fix, but not as a pull request of this `
        + 'repository (#<n>); not applied');
    }
    if (theirs.refused.length) note('Reproduce', 'existing_fix', `named for verification, and not applied: ${theirs.refused.join('; ')}`);
    // An existing fix has no Diagnose phase: a stop named for it still ends the run before the fix is applied.
    if ((theirs.apply || theirs.ask) && stopHere('Diagnose')) {
      note('Reproduce', 'stopped', 'stop_after=Diagnose: an existing fix PR is applied without a Diagnose phase, so the run stops before applying it');
      return finish('stopped', 'Reproduce');
    }
    // The word is still missing where the stop that made the question idle was lifted since (the control file).
    if (theirs.ask) return askWhich('Reproduce');
  }
  if (theirs && theirs.apply) {
    const lacking = askForFix('Reproduce');
    if (lacking) return lacking;
    // One pull request is verified in a run, as for a CI failure: several applied together would show nothing of
    // each. The PR phase writes the comment for it, and the result says to post that, not to push a branch.
    const { pr: prs, head } = theirs.apply;
    C.existing_prs = [prs];
    note('Reproduce', 'existing_fix', `${describePr(theirs.apply)}: ${saidOf([theirs.apply], 'problem', 'triage')}; verified in place of a fix of the `
      + `run's own${theirs.others.length ? `. Not verified in this run, which takes one: ${theirs.others.map((p) => p.pr).join(', ')}` : ''}`);
    const wp = { id: 'WP1', kind: 'apply_pr', goal: `apply the existing fix ${prs}${head ? ` at ${head}` : ''} and complete what verification needs`,
      test: 'the issue reproduction no longer fails; the PR\'s own tests pass', files: [], depends_on: [], ...placedIn(theirs.apply) };
    const tried = await deliver([wp], gates, issueClaim, runPerf, prs);
    if (tried !== EXISTING_FAILED) return tried;
    // The existing fix did not pass: its comment is drafted, the task branch is back at the base, and the run goes
    // on to a fix of its own from here, as for an issue nobody had opened a pull request for.
    withoutUsablePr(`${prs} was open`);
  } else if (theirs && theirs.others.length) {
    // The user's word names none of the open pull requests, or says none: the run fixes the problem itself. Where
    // one of them is a fix the triage lists, a pull request is still open for the problem, and its priority stays.
    note('Reproduce', 'existing_fix', `${theirs.others.map(describePr).join(', ')}: open, and not applied: the task names the pull `
      + `requests the run may apply (apply_prs: ${theirs.said.join(', ')}), and none of these. The run fixes the problem itself`);
    withoutUsablePr('the triage took a fix PR for open');
  } else if (tri.action === 'push_existing_pr') {
    note('Reproduce', 'existing_fix', 'the triage found an open fix (push_existing_pr) and returned no open pull request of this '
      + 'repository to apply: the run fixes the problem itself');
    // The triage set the priority as for a problem with an open fix, and returned none of this repository that is
    // open: the problem has the priority it has without one, unless a fix is open in another repository.
    withoutUsablePr('the triage took a fix PR for open');
  }

  enter('Diagnose');
  const dg = await call('investigator', 'diagnose', inputs(), DIAG);
  if (!dg) {
    note('Diagnose', 'fail', 'no diagnosis');
    return finish('blocked', 'Diagnose');
  }
  // Triage graded the configuration the report gave; the experiments can show the failure under one graded
  // otherwise (sglang #46831: P1 for a flag, then the same abort at the default). The rest of the run, the
  // workaround a component's defect gets included, goes by what they show. A regrade without its reason is not one,
  // and a raise is not one without the command of its experiment either: the fix is verified on that configuration
  // too (regrade_repro), not only on the one reported. The priority before it may already be priority_without_pr's,
  // not Triage's. The PR engineer and the reviewer get priority_regrade: a workaround it brings says why it exists,
  // and its reason is checked. Recorded before the verdict, so that a run ending here names the root cause last.
  const regrade = String(dg.priority || '').trim();
  let untaken = '';
  if (regrade && regrade !== C.priority) {
    const why = String(dg.priority_reason || '').trim();
    const cmd = String(dg.priority_cmd || '').trim();
    const rank = (p) => (['P0', 'P1', 'P2'].includes(p) ? Number(p[1]) : 9);
    const raise = rank(regrade) < rank(C.priority);
    if (why && (cmd || !raise)) {
      note('Diagnose', 'priority', `${C.priority} before Diagnose, ${regrade} after it: ${why}`);
      C.priority_regrade = R.priority_regrade = { from: C.priority, to: regrade, reason: why, ...(raise ? { cmd } : {}) };
      C.priority = R.priority = regrade;
      if (raise && cmd !== reproCmd) gates.push({ gate: 'regrade_repro', cmd, expect: 'fixed' });
    } else {
      note('Diagnose', 'priority', why
        ? `${regrade} returned without the command of the experiment that shows it: the run stays ${C.priority}`
        : `${regrade} returned without the rule and the experiment for it: the run stays ${C.priority}`);
      untaken = regrade;
    }
  }
  note('Diagnose', dg.verdict, dg.root_cause);
  // A component is recorded only with a diagnosis that establishes the root cause: one that is inconclusive, or
  // that puts the cause outside AMD code, names no component for a human to file an issue with.
  const noDraft = ['fix_needed', 'baseline_bug'].includes(dg.verdict) ? componentCause(dg, dg.summary) : '';
  if (noDraft) {
    note('Diagnose', 'fail', noDraft);
    return finish('blocked', 'Diagnose');
  }
  // A P0 the diagnosis lowered without what it rests on stays P0, but the diagnosis planned for the grade it
  // returned: for a component's defect that is no workaround, and no workaround is not a finding that none serves.
  if (untaken && dg.verdict === 'fix_needed' && C.component_issue && C.priority === 'P0' && !(dg.work_packages || []).length) {
    note('Diagnose', 'fail', `the diagnosis planned for ${untaken}, which the run did not take: the issue stays P0, which gets a `
      + 'workaround for a component\'s defect, and the diagnosis gave none; a human decides whether one serves');
    return finish('blocked', 'Diagnose');
  }
  // What the framework does about a component's defect goes by the priority: only a P0 gets a workaround here.
  // Any other issue ends with the root cause, the reply and the issue drafted for the component.
  if (C.component_issue && C.priority !== 'P0') {
    note('Diagnose', 'component', `the root cause is in ${C.component_issue.component} and the issue is ${C.priority}: `
      + 'no workaround in the framework, which only a P0 gets; the issue for the component is drafted'
      + `${C.component_issue.summary ? `. ${C.component_issue.summary}` : ''}`);
    return finish('diagnosed', 'Diagnose');
  }
  // The baseline's bug is what the issue reported: the reply explains it as the cause, not as something else seen.
  if (dg.verdict === 'baseline_bug' && dg.known_issue) R.known_issues.push({ ...dg.known_issue, cause_of_this_issue: true });
  if (dg.verdict !== 'fix_needed' || !(dg.work_packages || []).length) return finish('diagnosed', 'Diagnose');
  if (stopHere('Diagnose')) return finish('stopped', 'Diagnose');
  const lacking = askForFix('Diagnose');
  if (lacking) return lacking;

  return deliver(dg.work_packages, gates, issueClaim, runPerf);
}

// A pull request someone else opened runs its author's code on this machine, next to the keys its agents hold.
// The run applies one only on the user's word: the task names the pull requests the run may apply (apply_prs),
// or a word such as "none", and then nothing is asked. Nothing else stands for that word. Not what the Intake
// read into a request, which is a model's reading: it is asked about. Not what the classification says of the
// author: an association (member, collaborator) does not show that the author can put code on main, and the
// run has no way of its own to look that permission up. So a pull request the task does not name is asked
// about, whoever wrote it.
// What the user names is looked up all the same (C.named_prs, for Classify): only a pull request the
// classification returns as open, with the commit its branch is at, is applied, so that a closed or a merged
// one is not reported as an open fix and the run knows which revision it verified.
// One pull request is verified in a run: several applied together would show nothing of each.
// An issue goes by the same word (runIssue). Its triage lists the open pull requests, and may give one by its
// number alone: `needHead` false takes such a one for open, and leaves the commit to the implementer, whose
// fetch the ledger records.
const describePr = (p) => `${p.pr}${p.author ? ` by ${p.author}` : ''}${p.association ? ` (${p.association.toLowerCase()})` : ''}`;
// What is said of open pull requests where the user decides whether their code runs here: a fix the triage or
// the classification found, or one the task names that it does not itself find to fix the problem (fixes:
// false). The user is told which, and not that every one of them is said to be a fix.
function saidOf(prs, what, by) {
  const lookedUp = prs.filter((p) => !p.fixes).map((p) => p.pr);
  if (!lookedUp.length) return `open, and said to fix this ${what}`;
  const not = `named by the task, and not found to fix this ${what} by the ${by}`;
  if (lookedUp.length === prs.length) return `open, ${not}`;
  return `open. ${prs.filter((p) => p.fixes).map((p) => p.pr).join(', ')}: said to fix this ${what}. ${lookedUp.join(', ')}: ${not}`;
}
// A repository as <owner>/<repo>, from that or from a remote's URL (https or ssh, with or without .git).
function repoName(v) {
  const m = /([\w.-]+\/[\w.-]+?)(?:\.git)?\/?$/.exec(String(v || '').trim());
  return m ? m[1].toLowerCase() : '';
}
// The repository a pull request is in goes with the package that applies it. The run takes the triage's or the
// classification's word for it, and has no checkout to hold that word against: the implementer has, and fetches
// a pull request by its number from `origin` only where `origin` is that repository (implementer.md). The same
// number in another repository is another pull request than the one the user named.
const placedIn = (p) => (p.repo ? { repo: p.repo } : {});
function existingFix(found, needHead = true) {
  const { said, read } = namedPrs();
  const isPr = (p) => /^#\d+$/.test(p);
  const named = (Array.isArray(found) ? found : [])
    .map((p) => (typeof p === 'string' && !needHead ? { pr: p, state: 'open' } : p)).filter((p) => p && typeof p === 'object')
    .map((p) => ({ pr: String(p.pr || '').trim(), repo: String(p.repo || '').trim().toLowerCase(), author: String(p.author || '').trim(),
      association: String(p.association || '').trim().toUpperCase(), head: String(p.head || '').trim(),
      state: String(p.state || '').trim().toLowerCase(),
      // false: a pull request the task names, looked up, which the triage does not itself find to fix the problem
      fixes: p.fixes !== false }))
    .filter((p) => p.pr)
    // The checkout fetches a pull request from `origin` by its number (Setup says which repository that is). One
    // returned under such a number and placed in another repository is that repository's, whatever it is called
    // here: fetched from origin it would be another pull request than the one named, so it goes under its full
    // name, and is not applied. One returned without a repository is origin's: the number says so.
    .map((p) => {
      const origin = String(C.origin_repo || '');
      if (!isPr(p.pr) || !origin) return p;
      return p.repo && p.repo !== origin ? { ...p, pr: `${p.repo}${p.pr}` } : { ...p, repo: origin };
    })
    // The same pull request listed twice is one: a candidate once, and gone with it where it fails. It is the same
    // under one name where the repositories agree or one entry gives none. The two entries are read together, and
    // a doubt decides against the pull request: it is open only where both have it so (a number alone is taken
    // for open, which is no finding), and a fix only where neither says that it is none. Nothing is applied, or
    // counted as an open fix, on the more hopeful of two entries. Where it is and which commit its branch is at
    // come from whichever entry gives them.
    .reduce((kept, p) => {
      const i = kept.findIndex((q) => q.pr === p.pr && (!q.repo || !p.repo || q.repo === p.repo));
      if (i < 0) return [...kept, p];
      const q = kept[i];
      kept[i] = { ...q, state: q.state === 'open' ? p.state : q.state, fixes: q.fixes && p.fixes, repo: q.repo || p.repo,
        head: q.head || p.head, author: q.author || p.author, association: q.association || p.association };
      return kept;
    }, []);
  const here = named.filter((p) => isPr(p.pr));
  const usable = here.filter((p) => p.state === 'open' && (p.head || !needHead));
  const refs = (words) => [...new Set(words.map(prRef).filter(Boolean))];
  const byUser = refs(said);
  const seems = refs(read); // what the Intake read into the request: asked about, first among the candidates
  // The user's word decides when it names a pull request or says none, and one of the two only. Any other
  // answer ("not sure", a sentence) decides nothing: taken for "none", it would send the run to a fix of its own.
  const none = said.some((w) => /^"?none"?$/i.test(w));
  // Where Setup did not say which repository origin is, a pull request can still be without one here (an issue's
  // triage may give a number alone), and a word that names its repository (a URL) cannot be held against it: the
  // number may be another repository's. Taken for "not found", it would send the run to a fix of its own in place
  // of the pull request the user asked for; matched by the number, it could run a pull request the user did not
  // name. Such a word decides nothing, and the run asks.
  const numberOf = (ref) => ref.slice(ref.lastIndexOf('#'));
  const unplaced = byUser.filter((ref) => ref.lastIndexOf('#') > 0 && !usable.some((p) => samePr(ref, p))
    && usable.some((p) => !p.repo && p.pr === numberOf(ref)));
  const worded = none ? !byUser.length : byUser.length > 0; // the word names a pull request, or says none
  const decided = worded && !unplaced.length;
  const apply = decided ? byUser.map((ref) => usable.find((p) => samePr(ref, p))).find(Boolean) || null : null;
  // What the task or the request names and the run cannot apply, each with why.
  const refused = (byUser.length ? byUser : seems).filter((ref) => !unplaced.includes(ref) && !usable.some((p) => samePr(ref, p))).map((ref) => {
    const p = here.find((x) => samePr(ref, x));
    return `${ref}: ${!p ? `the ${needHead ? 'classification' : 'triage'} did not find it as a pull request of this repository`
      : p.state !== 'open' ? `it is ${p.state || 'not said to be open'}` : 'the commit its branch is at is not known'}`;
  });
  const first = usable.filter((p) => seems.some((ref) => samePr(ref, p)));
  const candidates = [...first, ...usable.filter((p) => !first.includes(p))];
  const others = candidates.filter((p) => p !== apply);
  const out = { apply, others, said, refused, foreign: named.filter((p) => !isPr(p.pr)), ask: null };
  if (!decided && candidates.length) {
    const who = candidates.map(describePr).join(', ');
    const confirm = first.map((p) => p.pr);
    out.ask = { who, candidates, question: { field: 'apply_prs',
      question: `${who}: ${saidOf(candidates, 'failure', needHead ? 'classification' : 'triage')}. Verifying a pull request runs its code and its tests on this machine, next `
        + 'to the keys the agents hold, so the run applies one only on your word. '
        + `${said.length && !worded ? `${JSON.stringify(said.join(', '))} does not say which: it names no pull request, or one and "none" at once. ` : ''}`
        + `${confirm.length ? `The request seems to name ${confirm.join(', ')}: say so here to confirm it. ` : ''}`
        + `${unplaced.length ? `${unplaced.join(', ')} names a repository, and ${unplaced.map(numberOf).join(', ')} was found without one: `
          + 'say the number here if that is the pull request you mean. ' : ''}`
        + 'Which one should the run verify? Its number, or "none" to have the run fix the failure itself.',
      why: "a pull request is someone else's code: it runs on this machine only on your word",
      options: [...candidates.map((p) => p.pr), 'none'] } };
  }
  return out;
}

async function runCi() {
  const early = await start(false);
  if (early) return early;

  enter('Classify');
  // Classify runs every test of the task on main, three times each: it is told its limit, so that it runs what
  // fits and hands the rest over (unchecked) instead of losing its answer to the timeout.
  const cl = await call('ci_guardian', 'classify', inputs({ time_limit_min: minutes(timeoutFor('ci_guardian', 'classify')) }), CLASSIFY);
  if (!cl) {
    note('Classify', 'fail', 'no classification');
    return finish('blocked', 'Classify');
  }
  const failingCmd = String(cl.failing_test_cmd || '').trim();
  const handOver = cl.failure_class === 'infrastructure' || cl.failure_class === 'flaky';
  Object.assign(C, { triage_path: cl.triage_path, failing_test_cmd: failingCmd, failure_class: cl.failure_class });
  // main is judged first, in the environment of the lane that failed: its newest image, its GPU model, its node
  // count (ci_triage.md §2). A test that passes there leaves nothing to fix: the job ran an older image, or a fix
  // has merged since. No fix, and no reply: a ci task has nobody to answer. One this machine cannot run as that
  // lane does is handed over, since a run in another environment shows nothing either way. Only a failure that
  // main shows there is classified and fixed.
  const onMain = String(cl.on_main || 'fails').trim().toLowerCase();
  // A cluster is several tests, on one lane or more: what was run says nothing of what was not. Kept whole in the
  // result and for the report, however the run ends: a note keeps 600 characters of it.
  const unchecked = String(cl.unchecked || '').trim();
  if (unchecked) C.unchecked = R.unchecked = unchecked;
  // A failure that is the CI's own (a runner lost, an image that did not pull, a full disk) or an intermittent one
  // is handed over whatever a run of the test on main shows: a green rerun here does not make the job's failure
  // go away, and its class and evidence go to the CI's maintainers below.
  if (onMain === 'passes' && !handOver) {
    if (unchecked) {
      note('Classify', 'handed_off', `what was run passes on main, and part of the task was not run: ${unchecked}; ${cl.evidence}`);
      return finish('handed_off', 'Classify');
    }
    const fixedBy = String(cl.fixed_by || '').trim();
    if (fixedBy) C.fixed_by = R.fixed_by = fixedBy;
    note('Classify', 'passes_on_main', `${fixedBy ? `fixed by ${fixedBy}: ` : ''}${cl.evidence}`);
    return finish(fixedBy ? 'fixed_on_main' : 'not_reproduced', 'Classify');
  }
  if (onMain === 'not_run' && !handOver) {
    note('Classify', 'handed_off', `main was not judged where the task needs it (the lane's environment, the task's own tree): ${cl.evidence}`
      + `${unchecked ? `; not run: ${unchecked}` : ''}`);
    return finish('handed_off', 'Classify');
  }
  if (!cl.failure_class) {
    note('Classify', 'fail', 'main fails on the lane, and the failure has no class');
    return finish('blocked', 'Classify');
  }
  // What fails is fixed, or handed over. The part of the task that was not run, or that fails only now and then
  // next to tests that fail every time, stays outside it: nothing this run does answers for it, and the run
  // record and the result say so.
  if (unchecked) {
    note('Classify', 'unchecked', `part of the task is outside what this run answers for (not run here, or intermittent): ${unchecked}`);
  }
  if (!handOver && !failingCmd) {
    note('Classify', 'fail', `${cl.failure_class} without a failing_test_cmd; the failing_test gate needs one`);
    return finish('blocked', 'Classify');
  }
  // A failure on a number the test measures is a performance problem: fixed when that number comes back, which
  // G5 measures whatever the fix changes, a moved threshold included. Any other fix is measured when it changes
  // code the server runs, and is no slower than the base (validation_doctrine.md, G5 for a fix).
  const perfFailure = cl.performance === true;
  const ciClaim = perfFailure ? String(cl.perf_claim || '').trim() : NO_SLOWER;
  if (!handOver && perfFailure && !ciClaim) {
    note('Classify', 'fail', 'a performance failure classified without a perf_claim: the number the fix must restore');
    return finish('blocked', 'Classify');
  }
  // A failure on a score the test measures is an accuracy problem, fixed when that score comes back: G2
  // measures it whatever the fix changes, so that a threshold moved in the test passes for nothing
  // (validation_doctrine.md, G2 for an accuracy problem in CI). The verify engineer reads the claim.
  const accFailure = cl.accuracy === true;
  const accClaim = accFailure ? String(cl.accuracy_claim || '').trim() : '';
  if (!handOver && accFailure && !accClaim) {
    note('Classify', 'fail', 'an accuracy failure classified without an accuracy_claim: the score the fix must restore');
    return finish('blocked', 'Classify');
  }
  if (!handOver && accClaim) C.accuracy_claim = accClaim;
  note('Classify', cl.failure_class, `${perfFailure ? 'performance: ' : ''}${accFailure ? 'accuracy: ' : ''}${cl.evidence}`);
  if (handOver) return finish('handed_off', 'Classify');
  if (stopHere('Classify')) return finish('stopped', 'Classify');

  const gates = [{ gate: 'failing_test', cmd: failingCmd, expect: 'pass on every lane it failed on' }];
  // An open pull request that already fixes the failure is verified, not written again, as for an issue
  // (push_existing_pr): no culprit is searched for, the failing test is the gate the pull request must pass, and
  // the PR phase writes a verification comment for it. One that has merged is not listed: main has its fix.
  const fix = existingFix(cl.existing_prs);
  if (fix.foreign.length) {
    note('Classify', 'existing_fix', `${fix.foreign.map((p) => p.pr).join(', ')}: named as a fix, but not as a pull request of this `
      + 'repository (#<n>); not applied');
  }
  if (fix.refused.length) note('Classify', 'existing_fix', `named for verification, and not applied: ${fix.refused.join('; ')}`);
  if (fix.apply || fix.ask) {
    // An existing fix has no Bisect phase: a stop named for it still ends the run before the fix is applied.
    if (stopHere('Bisect')) {
      note('Classify', 'stopped', 'stop_after=Bisect: an existing fix PR is applied without a Bisect phase, so the run stops before applying it');
      return finish('stopped', 'Classify');
    }
  }
  if (fix.ask) {
    note('Classify', 'needs_input', `${fix.ask.who}: ${saidOf(fix.ask.candidates, 'failure', 'classification')}. Verifying it runs its code on this machine: `
      + 'the run applies it only on the user\'s word');
    R.questions = [fix.ask.question];
    return finish('needs_input', 'Classify');
  }
  if (fix.apply) {
    const lacking = askForFix('Classify');
    if (lacking) return lacking;
    const { pr, head } = fix.apply;
    C.existing_prs = [pr];
    C.existing_pr = fix.apply;
    note('Classify', 'existing_fix', `${describePr(fix.apply)}: ${saidOf([fix.apply], 'failure', 'classification')}; verified in place of a fix of the run's `
      + `own${fix.others.length ? `. Not verified in this run, which takes one: ${fix.others.map((p) => p.pr).join(', ')}` : ''}`);
    const wp = { id: 'WP1', kind: 'apply_pr', goal: `apply the existing fix ${pr} at ${head} and complete what verification needs`,
      test: 'the failing test passes on every lane it failed on; the PR\'s own tests pass', files: [], depends_on: [], ...placedIn(fix.apply) };
    const tried = await deliver([wp], gates, ciClaim, perfFailure ? true : 'fix', pr);
    if (tried !== EXISTING_FAILED) return tried;
    // The existing fix did not pass: its comment is drafted, the task branch is back at the base, and the run goes
    // on to Bisect and a fix of its own, as for a failure nobody had opened a pull request for (ci_triage.md §2).
  } else if (fix.others.length) {
    note('Classify', 'existing_fix', `${fix.others.map(describePr).join(', ')}: open, and not applied: the task names the pull requests `
      + `the run may apply (apply_prs: ${fix.said.join(', ')}), and none of these. The run fixes the failure itself`);
  }

  enter('Bisect');
  const bi = await call('ci_guardian', 'bisect', inputs(), BISECT);
  // A component's defect is drafted for its repository whether or not the lane can be fixed here: the draft is
  // recorded before anything below ends the run.
  const noDraft = bi && bi.confirmed === true ? componentCause(bi, bi.evidence) : '';
  if (!bi || bi.confirmed !== true || !(bi.work_packages || []).length) {
    note('Bisect', 'fail', bi ? `culprit ${bi.culprit} not confirmed or no fix planned` : 'no bisect result');
    return finish('blocked', 'Bisect');
  }
  C.culprit = bi.culprit;
  note('Bisect', 'pass', `culprit ${bi.culprit}`);
  // The lane is fixed as any other, by the pin or the fix forward; the component's defect gets its draft besides.
  if (noDraft) {
    note('Bisect', 'fail', noDraft);
    return finish('blocked', 'Bisect');
  }
  if (stopHere('Bisect')) return finish('stopped', 'Bisect');
  const lacking = askForFix('Bisect');
  if (lacking) return lacking;

  return deliver(bi.work_packages, gates, ciClaim, perfFailure ? true : 'fix');
}

async function runPerf() {
  const early = await start(true);
  if (early) return early;
  if (RESUME === 'verify') return resumeVerify((c) => c || 'the planned gain');

  enter('Profile');
  const pf = await call('perf_engineer', 'profile', inputs(), PROFILE);
  if (!pf) {
    note('Profile', 'fail', 'no profile');
    return finish('blocked', 'Profile');
  }
  if (String(pf.not_run || '').trim()) {
    note('Profile', 'fail', `not run: ${String(pf.not_run).trim()}`);
    return finish('blocked', 'Profile');
  }
  if (pf.path_ok !== true) {
    note('Profile', 'fail', `the profiled run did not take the intended path: ${pf.path_evidence || 'no evidence given'}`);
    return finish('blocked', 'Profile');
  }
  C.analysis_path = pf.analysis_path;
  const opps = pf.opportunities || [];
  note('Profile', 'pass', `${opps.length} opportunit${opps.length === 1 ? 'y' : 'ies'}: ` +
    opps.map((o) => `${o.id}:${o.kind}(${o.owner})`).join(', '));
  if (stopHere('Profile')) return finish('stopped', 'Profile');

  enter('Plan');
  const plan = await call('architect', 'perf_plan', inputs({ opportunities: opps, apply_prs: APPLY_PRS }), PERF_PLAN);
  if (!plan || plan.gate_ok !== true) {
    note('Plan', 'fail', 'plan gate not met');
    return finish('blocked', 'Plan');
  }
  for (const h of plan.handoffs || []) {
    // Kernel hand-offs wait for the Kernel stage; other owners (Hyperloom) are recorded.
    R.handoffs.push(h.owner === 'kernel_workflow' ? { ...h, source: 'plan' } : { ...h, source: 'plan', status: 'recorded' });
  }
  const kernelHandoffs = R.handoffs.filter((h) => h.owner === 'kernel_workflow').length;
  if (!(plan.work_packages || []).length) {
    if (kernelHandoffs && KERNEL_BACKEND !== 'none') {
      note('Plan', 'kernel_only', `${kernelHandoffs} kernel hand-off(s) for kernel_backend=${KERNEL_BACKEND}`);
      return deliver([], [], plan.perf_claim || 'the planned gain', true);
    }
    note('Plan', 'no_work', `${(plan.handoffs || []).length} hand-off(s), nothing for InferPilot`);
    for (const h of R.handoffs) if (!h.status) h.status = 'recorded';
    return finish('handed_off', 'Plan');
  }
  note('Plan', 'pass', `${plan.work_packages.length} work package(s); claim: ${plan.perf_claim || 'none'}`);
  if (stopHere('Plan')) return finish('stopped', 'Plan');

  return deliver(plan.work_packages, [], plan.perf_claim || 'the planned gain', true);
}

async function runScan() {
  enter('Collect');
  const sources = Array.isArray(A.sources) && A.sources.length ? A.sources : ['ci', 'issues', 'upstream'];
  const rescan = A.rescan === true || String(A.rescan).toLowerCase() === 'true';
  const col = await call('scout', 'collect', inputs({ sources, since: String(A.since || ''), rescan,
    upstream_repos: Array.isArray(A.upstream_repos) ? A.upstream_repos : [] }), COLLECT);
  // One report a day: a scan from the last 24 hours makes the run ask before it starts another.
  if (col && col.lock === 'skipped' && !rescan) {
    const r = col.recent || {};
    const when = r.at || 'the last 24 hours';
    const where = r.url || r.run_dir || 'this container';
    note('Collect', 'needs_input', `a scan from ${when} exists: ${where}`);
    const questions = [{ field: 'rescan', question: `A daily report from ${when} exists (${where}). Scan again anyway?`,
      why: 'one report a day is enough: another scan repeats the same API calls and agent work', options: [true, false] }];
    Object.assign(R, { status: 'needs_input', stopped_at: 'Collect', recent: r, questions,
      next: { say: `A daily report from ${when} exists (${where}); scan again only if a fresh one is needed.`,
        ask: questions, rerun_with: stopHandedOn({ answers: { rescan: true } }) } });
    log(`[inferpilot] mode=scan status=needs_input: a scan from ${when} exists (${where})`);
    return R;
  }
  if (col && col.lock === 'busy') {
    note('Collect', 'busy', `another InferPilot task holds this machine${col.notes ? `: ${col.notes}` : ''}`);
    return finish('busy', 'Collect');
  }
  if (!col || !col.run_dir) {
    note('Collect', 'fail', 'no candidates');
    return finish('blocked', 'Collect');
  }
  C.run_dir = col.run_dir;
  C.candidates_path = col.candidates_path;
  // The model support dashboard as this scan leaves it (scripts/model_support.py): the scout brings it up to date
  // there, and the dispatcher has it written into the daily report, where it is kept: the next scan goes on from
  // that report, and no scan writes the repository's table.
  C.model_support_path = `${col.run_dir}/model_support.json`;
  // What the scout said of its collection goes on with it: where it left no dashboard, the dispatcher makes one
  // without the code, and is to know why there is none. Where the scout's own stopped because this checkout's
  // table is older than the last report's, nobody makes one, whatever the dispatcher returns.
  C.scout_notes = String(col.notes || '').trim();
  C.dashboard_outdated = col.dashboard_outdated === true;
  if (C.dashboard_outdated) R.dashboard_outdated = true; // for the report of a scan that ends before or in Dispatch too
  note('Collect', 'pass', `${JSON.stringify(col.counts || {})}${C.dashboard_outdated
    ? '; model support dashboard: not made, this checkout\'s table is older than the last report\'s' : ''}`);
  if (stopHere('Collect')) return finish('stopped', 'Collect');

  enter('Dispatch');
  const dp = await call('dispatcher', 'dispatch', inputs(), DISPATCH);
  if (!dp) {
    note('Dispatch', 'fail', 'no ranking');
    return finish('blocked', 'Dispatch');
  }
  C.queue_path = dp.queue_path;
  const top = (dp.top || []).slice(0, 20);
  // The dispatcher's files keep its own mark: the report corrects them before the daily report is shared.
  R.long_corrected = top.filter((t) => t.long !== true && isLong(t)).map((t) => ({ rank: t.rank, task: t.task, gpu_h: gpuHours(t) }));
  R.queue = top.map((t) => (isLong(t) ? { ...t, long: true } : t));
  // The cells of the model support dashboard that changed since the one the scan started from (the previous report's,
  // else the repository's), as the dispatcher counted them when it had the dashboard written into the daily report
  // (section 5).
  R.matrix_changes = Number.isFinite(Number(dp.matrix_changes)) ? Math.max(0, Math.round(Number(dp.matrix_changes))) : 0;
  // No dashboard was made: the last report was written with a newer table than this checkout has, and a scan that
  // went on without what it has more would share a smaller one in its place. The queue stands; the report is kept.
  R.dashboard_outdated = dp.dashboard_outdated === true || C.dashboard_outdated === true;
  note('Dispatch', 'pass', `${(dp.top || []).length} ranked; model support dashboard: ${R.dashboard_outdated
    ? 'not made, this checkout\'s table is older than the last report\'s' : `${R.matrix_changes} cell(s) changed`}`);
  return finish('queued', 'Dispatch');
}

const RUNNERS = { feature: runFeature, issue: runIssue, ci: runCi, perf: runPerf, scan: runScan };
log(`[inferpilot] mode=${MODE} inferpilot_dir=${INFERPILOT} framework=${C.framework}${C.framework_dir ? ` (${C.framework_dir})` : ''}`);
if (ROUTES[MODE]) logRoute(ROUTES[MODE]);
// A load of more than two days is said before anything starts, by the run itself, with whose word turned it on.
// What the Intake read from a request is a model's reading: the line says so, and how the task runs without the
// gate, while nothing has started.
if (STRESS_FROM) {
  log(`[inferpilot] stress is on, ${STRESS_SAID[STRESS_FROM]}: Verify runs G3, the workload stress test, the client kept up for more `
    + `than 48 hours against one server${STRESS_FROM === 'inferred' ? '. stress=false, in the call or as an answer, runs the task without it' : ''}`);
}
if (C.container) log(`[inferpilot] container=${C.container}`); // the runner stops what the run started there
try {
  return await RUNNERS[MODE]();
} catch (e) {
  if (e instanceof StopRequested) return finish('stopped', e.message);
  throw e;
}
