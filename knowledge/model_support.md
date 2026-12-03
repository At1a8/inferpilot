# Model support dashboard — which sglang features each roadmap model supports

One row per model and platform, one column per feature, and in each cell what sglang's main and its pull
requests show for that model with that feature. Read this in `mode=scan`: the scout makes the dashboard
anew from the repository's table (Collect), and the dispatcher puts it in the scan log (Dispatch).
No scan goes on from an earlier one's. It started as InferPilot's issue #72.

It is the first order of the matrix in `composability.md`: **each feature on its own**. A cell is one
model with one feature, independent of every other cell (DeepSeek-V4.1-Flash + PCP), and says nothing of
that feature running together with another one. Combinations (Qwen3.8 + PCP + PD) come later.

**Nothing is run for it.** A cell says what the code and its pull requests show, not that the
combination passed on a machine: it is not yet *available* as `composability.md` §3 defines it, which
takes a passing run on that platform.

## 1. Rows

A model has a row when it is either:

- one of the SOTA models of the quarter's AMD roadmap issue, section *New SOTA Models and performance*
  (2026 Q4, sgl-project/sglang#46462: Muse Spark Open, DeepSeek-V4.1, MiniMax-M3.1, Kimi-K3.1, Qwen3.8
  Flash, GLM-5.3 and GLM-5.3-Flash); or
- a SOTA model released within the last 6 months. Rows for the models this rule adds are still to come.

GLM-5.3 and GLM-5.3-Flash share a roadmap entry. The original rows were checked
as Muse Spark Open 816B-A42B, DeepSeek-V4.1-Flash, MiniMax-M3.1-Flash, Kimi-K3.1-Pro, Qwen3.8-Flash-Next
(its hosted variant is served as `qwen3.8-flash`) and GLM-5.3-Flash (`checked_as` in the store).
Track [amd/GLM-5.3-Quark-MXFP4-AttnFP8](https://huggingface.co/amd/GLM-5.3-Quark-MXFP4-AttnFP8)
separately: it is the non-Flash `GlmMoeDsaForCausalLM` checkpoint with MXFP4 experts and block-FP8 attention.
It uses the DeepSeek weight loader, not Flash's `glm5_next` loader. Neither Flash results nor a recipe for
the native FP8 checkpoint establish support for this one.

Each model has a row per platform. The first is sglang main on NVIDIA (CUDA), where these features land
first; `↳ AMD` is ROCm on MI35x (gfx950, the platform `rocm-gfx950` of the feature skills). A CUDA
result is not evidence for an AMD row (`composability.md` §3): its cell cites what ROCm takes, an AMD
pull request, a test under `test/registered/amd/`, an AMD section of the cookbook, or code a startup
check accepts on HIP.

## 2. Columns

The columns come from the SGLang 1.0 Release Tracker (sgl-project/sglang#50045), section *What SGLang
offers*, starting with its *Production serving* list:

| *Production serving* in the tracker | Columns |
|---|---|
| Aggregated and prefill-decode (PD) disaggregated serving | Aggregated, PD |
| Parallelism support: TP, DP, EP, PP, DCP, PCP, and SP | TP, DP (DP attention, `--attn-dp-size`), EP, PP, DCP, PCP, SP |
| HiCache, Linker, and HiSparse | HiCache, Linker, HiSparse |
| Unified memory | Unified memory |

and from eight more that sglang switches on one by one and that differ from model to model, found in
its server arguments (`python/sglang/srt/arg_groups/fields/`), its guides
(`docs/docs/advanced_features/`), the tracker, the AMD roadmap and the general roadmap
(sgl-project/sglang#42473):

| Where it comes from | Columns |
|---|---|
| *Speculative decoding*, in the tracker's *Performance* list and in the general roadmap; the AMD roadmap's goal of SD / DSpark / DFLASH / MTP for all major models | MTP (the checkpoint's own draft layer), DSpark, DFlash |
| *CUDA graph support, including breakable and full-graph capture*, in the tracker | Prefill CUDA graph (`--cuda-graph-backend-prefill breakable`) |
| Encoder-prefill-decode disaggregation (`docs/docs/advanced_features/epd_disaggregation.mdx`), a third serving mode next to aggregated and PD | EPD (`--encoder-only`, `--language-only`) |
| *Quantization*, in the general roadmap's support matrix; *Quantization and Quark* in the AMD roadmap | FP4 weights (MXFP4 or NVFP4 experts) |
| *Multi-LoRA Serving* in the general roadmap | LoRA (`--enable-lora`) |
| *Monokernel/Megakernel*, in the AMD roadmap's focus | AMD monokernel (`--enable-amd-monokernel`), which the plugin sgl-project/sgl-amd-mono serves; it does not apply to an NVIDIA row |

Reviewed in the same sources and left out for now:

- **Built on another column, or on for every model.** KV cache sharding (on a PD prefill worker); DWDP
  (it sets DP attention and EP, and Kimi-K3's runs on a PD prefill worker); overlap scheduling, on by
  default for every model, and two-batch and single-batch overlap, which run with EP's all-to-all
  backends.
- **A dimension of its own.** The precision of the KV cache (`--kv-cache-dtype`): it needs a column per
  dtype, and several models fix their own.
- **Backends and variants of a column.** MoRI under EP and under PD; the KV stores behind HiCache and
  the Linker (Mooncake, UMBP), and LMCache; adaptive, N-gram and parallel speculation; elastic EP and
  EPLB.
- **Not searched.** The NVIDIA megakernel and its plugins.
- **Operations rather than serving features.** Multi-node distributed inference, fast engine recovery,
  weight updates for RL, the PD KV checksum, tracing.
- **API features of a model, not serving features.** Multimodal input, tool-call and reasoning parsers,
  structured output.

## 3. Cells

A cell holds entries, the older first, one per line in the report:

| Entry | Meaning | Counted as |
|---|---|---|
| `#n` | a merged pull request that is about this combination: it names the feature and the model, or the architecture the model shares (DeepSeek-V4 for V4.1), or it added the test or the measured recipe which runs it | supported |
| `(#n)` | the combination is reachable through this merged pull request's code and passes the startup checks, but no test or measured recipe runs it for this model | reachable |
| `open #n`, `draft #n` | a pull request that is not merged and says it brings the combination; `into <branch>` names its base when that is not main | in a pull request |
| `merged #n into <branch>` | such a pull request, merged into a branch that is not main: main does not have it | in a pull request |
| `closed #n` | such a pull request, closed without merging; listed only where nothing merged or open covers the cell | nothing found |
| `mono#n`, `mono@<sha>` | a pull request of sgl-project/sgl-amd-mono, or a commit of it that had none, which the commit of the plugin that main pins has; with the states above. One that merged in the plugin is `merged mono#n into <branch>` until a reader finds it in the pinned commit | as above |
| ✗ | main refuses the combination at startup, or the model's cookbook page says it is not available there. With an open pull request beside it, the cell counts as in a pull request | refused |
| – | does not apply | not counted |
| empty | nothing found either way | nothing found |

Rules:

- ✗ and a pull request merged on main cannot both hold: main does not refuse what it has. Read main and
  write the one that holds.
- Where the code and a pull request's words differ, the code on main decides.
- A pull request's state (open, draft, closed, merged, its base) is GitHub's, on the day the dashboard
  was read. Only `#n` against `(#n)` is a reader's judgement. One exception: a pull request that merged
  into another branch and reached main with it keeps that branch as its base on GitHub. Where a scan
  found its commit on main (a lead), the scout may write it as on main.
- Change a cell only for evidence that can be named: a pull request, a test, a recipe, the check that
  refuses it. A cell nobody looked at stays as it was.

## 4. How a scan makes it

Every scan makes the dashboard anew, and its scan log carries it whole (section 5).
`model_support.json` next to this file is its definition (the rows, the columns and the words that name
them) and the table every scan starts from. No scan reads the dashboard of an earlier report: a scan
looks at the community as it is, and starts from nothing an earlier one left but what a human merged.
What a scan finds beyond the table shows in its report, and a scan that read everything proposes its
dashboard as the table, with the pull request its curator opens (step 6). No scan writes the file: the
table moves when that pull request is merged, and until then the next scan finds the same again.
Somebody may also edit the file (a row, a column, a cell) and have `python3 scripts/model_support.py
save` write it as it is kept. The further main has moved from the table, the more a scan has to read
again. `scripts/model_support.py` does what needs no judgement:

1. **Start** (`refresh`). From the repository's table, as of the day the table says it was read. Two
   scans of the same main give the same dashboard, in any container and whatever was scanned before.
   What a scan reports as changed is changed against the table. (The script can start from the
   dashboard of a report instead, `--previous`, with what that takes: a report is gone on from only
   when it reads whole, and not when a newer table wrote it. No scan gives it one.)
2. **Pull requests' states** (`refresh`). Every pull request a cell cites as open, draft or closed gets
   the state GitHub has now: a draft that is ready becomes `open #n`, one that closed `closed #n`, one
   that merged on main `#n`, and its cell loses a ✗, since the pull request said it brings the
   combination. A cell takes the states of all its pull requests at once. A pull request of the
   monokernel's plugin that merges is not thereby in the commit main pins: it becomes `merged mono#n
   into <branch>`, which counts as in a pull request, and the scout writes `mono#n` when the pinned
   commit has it. What a merge was taken to mean is the scout's to confirm on main, in the same scan; a
   report whose scan did not says *not confirmed on main*. A pull request that closes beside one that
   still covers its cell leaves the cell (§3): the report says that it closed. Where GitHub cannot be
   read for one of them, `refresh` writes what it has and ends with exit 4: the dashboard says what
   it could not read, and the scan log carries it so.
3. **Leads** (`refresh`). What only a reader can decide: pull requests opened since the table was
   read, still open or merged since into any branch, and commits merged on main since, whose title
   names a model and a feature of a cell that is not supported yet (a commit's files count too, when
   its title names one of the two); a commit to a file that holds a feature's startup checks (`checks`
   in the store) whose title names the feature, for the cells main refuses there on every platform,
   those of the models the title names or of every model when it names none; a commit on main whose
   title begins with *Revert* and names a pull request that a cell cites as merged, for those cells,
   the one lead a supported cell gets, since nothing else reads it again; and another commit of a
   repository that main pins (`pins` in the store: the AMD monokernel's plugin) than the table was
   read at, for every cell of the features kept there, since what that repository got or lost between
   the two is in no commit of main (a pin that cannot be read where the table says it is, is said).
   A cell that cites a pull
   request as open, or as merged into another branch, has not seen its commit on main: that commit is a
   lead for it. A lead found as a commit of main stays on main whatever base GitHub gives its pull
   request; one that GitHub's listing gave as merged, which does not say into what, takes the base
   GitHub gives it. The commits are those since the commit the table was read up to, and where a
   checkout lacks that one, those since the time it was read; a shallow checkout that lacks it has
   not every commit since: the dashboard says so, and is not read whole. A title tagged for a
   platform without a row
   (`[NPU]`, `[XPU]`) is no lead. The leads of the rows after the first come first, then the newest; a
   scan is given 40. A dashboard keeps 120, as many as a report has room for: those beyond are
   dropped, the last in that order, and the report names them. Every scan finds them all again, since
   it starts from the table: when there are more than a scan decides, it is time to bring the table
   up to date. When GitHub does not list every pull request opened since the table was read, or the
   checkout was not read whole, `refresh` ends with exit 4, like a pull request it could not read.
4. **Cells** (`set`, `skip`). The scout reads each lead, in the current main and on GitHub, and decides
   its cells by §3: a cell that changes is recorded with what shows it (`set`: one line of 400
   characters at most, which the report gives as it is), a lead that changes none with why (`skip`).
   A number GitHub has no pull request for is not written into a cell, and the commands take the
   scan's dashboard one at a time, so that none overwrites what another decided. A
   lead is decided cell by cell: a cell set with the lead's pull request is decided, and so is one set
   for a lead the scout names (a changed check and a revert have no pull request a cell could cite),
   and the lead with the last of the cells it lists. Only `skip` decides a lead whole. What is not
   decided is not lost: the report names the lead, and the next scan lists it again.
5. **Scan log** (`render`). The dispatcher has the dashboard written into the scan log: the cells that
   differ from the table the scan started from (step 1), each with its evidence, each platform's
   counts, the tables with those cells marked (`*new*`, which the section's legend gives as changed
   since the repository's table: it is the difference from the table, in every scan until the
   table has it, and no comparison with an earlier scan), and the leads the scan did not decide. It
   takes about 15,000 characters of the 65,536 an issue holds, and some 500 more for each cell that
   changed, up to 25,000 while the tables leave room for that: with more cells changed than fit, they
   are given with their pull requests alone, then by name, then by their number, the tables staying
   whole. The tables grow with the pull requests the cells cite; `render` prints what the section takes,
   and the report's other sections have the rest. The leads it lists take 6,000 characters at most;
   those there is no room for are named and dropped, like those beyond the 120. Every pull request is a
   link in it, in the changes as in the tables. What comes from outside (a title, a reason) is written
   so that GitHub takes nothing in it for a reference: the report is an issue of InferPilot's
   repository, where a bare `#n` is that repository's own and an `@name` notifies its account. A `#n`,
   a `GH-n` and an `@name` get a zero-width space after the mark, which reads the same, wherever they
   stand, and a link to github.com goes through the redirect like the dashboard's own.
   `scripts/scan_log.py check` does not let a scan log be shared without a dashboard that reads back
   whole.
6. **Table** (`scripts/propose_knowledge.py --table`). After a scan the curator gives the scan's
   dashboard to the script that opens its pull request, which makes the repository's table of it:
   the scan's cells, and the time and the commits it read at. The table is made on main as it is
   then, in the copy of main the script proposes from, and goes into the run's one pull request.
   No checkout's `model_support.json` is written for it, so no scan starts from a table that no
   human merged. Merged, it is the table the scans after it start from, and what they give as
   changed is changed since then. The description lists the cells that changed, with the pull
   requests that moved; what shows each is in section 5 of the scan's log, and the description
   carries no words from outside.
   - **Only a scan that read everything gives a table**, since the table says up to when all was
     read and a later scan lists what happened after: it started from the table main has, GitHub and
     the checkout were read for all the dashboard needs, every lead is decided and none was dropped,
     every merge a cell moved with is confirmed on main by a reader (step 2), and every pull request
     a reader wrote into a cell was read on GitHub. Any other scan gives none, and so does one that
     changed no cell: what it found is in its log, and the next scan finds it again.
   - **A cell that took no lead.** A cell that counted as supported when the leads were listed took
     none (step 3). Where a reader then set it to something else, the pull requests and commits for
     it since the table was read were shown to nobody: its cells go in, and the table keeps the time
     and the commits it was read at, so that the next scan lists them. Such a table says when its
     scan made it (`at` in `as_of`): every table a scan gives then changes the line with its times,
     and of two that started from the same table the second does not merge without a human.
   - **What is not proposed.** An edit of the table by hand in the curator's checkout is proposed as
     it is, like any change there, and the scan then gives none. A pull request that is not merged
     moves nothing: the next scan starts from the same table and proposes what it finds, the earlier
     one's cells among them, so the newest is the one to merge. Without a token that can write to
     InferPilot's repository nothing is proposed, and nothing is written for the table: the next
     scan gives its table again.

The store names what `refresh` searches titles and paths for: a model's `aliases` (and under `not` the
words of a sibling they would also match: MiniMax-H3 is no MiniMax-M3.1), a feature's `keywords`, the
`keywords` of a platform after the first, and `other_platforms`, the title tags of platforms without a
row. A model's optional `scope` recognizes a family `names` entry followed by a `with` qualifier in the
same title or file path: `glm53: Serve the MXFP4 checkpoint` and `GLM-5.3 MI355X AgentX TP4` name the
Quark row. A new model mention or a word in `until` ends that scope, so a Flash or GLM-5.2 checkpoint's
MXFP4 does not qualify an earlier `glm53`. When choosing platforms, the publisher in a known checkpoint
ID in the title is not a hardware tag; `[CUDA]` with `amd/GLM-5.3-Quark-MXFP4-AttnFP8` targets NVIDIA,
while `[AMD]`, MI355X and an AMD test directory remain hardware evidence.
Each phrase is words as a title or a path writes them, in any case; a space stands for `-`, `_`, a space
or nothing, a trailing `*` takes the letters and digits that follow (`kimi k3*` matches Kimi-K3.1
and `kimi_k31_pro`, not Kimi-K2.5), and a trailing `#` the digits that follow, the size a title gives a
parallelism with (`pp#` matches PP2 and PP16, not PPO). A new row or column is added there, with its
cells. One that is taken out, or renamed, has its old name listed under `retired`, and so has a
repository's prefix (`mono`): a report that still has it is read without it (`--previous`). `pins` says
where main pins the commit of another repository of the table: the file, and the pattern whose one
group is the commit. After an edit by hand, `python3 scripts/model_support.py
save` writes the file again as it is kept, a cell on a line.

Leads are a net with holes, and the scout is not held to them. On the table as it started, the title
of every pull request that was not merged names its cell (23 of 23). Of the 126 cells that cite a
merged pull request of sglang, the title names 59 and the files of its commit 27 more; the other 40 are
cells of a model's day-0 pull request beyond the ones its title names (TP, EP), and of tests and
recipes whose title names no feature. A lead's cells are where to start reading: a pull request that
brings a model up may bring more features than its title says, and any cell may be set for evidence
that can be named.

## 5. Why a cell is ✗, as the table started

Read from sglang main at `2c07dbe76b` (2026-11-25); paths are under `python/sglang/srt/`. A scan that
changes one of these cells gives the reason in its report.

- **PP**, DeepSeek-V4.1: `validate_deepseek_v41_features` in `arg_groups/deepseek_v4_hook.py` refuses
  pipeline parallelism.
- **PCP on AMD**, every row: `handle_context_parallelism` in `arg_groups/parallel_hook.py` takes prefill
  CP on HIP for `DeepseekV4ForCausalLM` only, and `validate_deepseek_v4_cp` then excludes DeepSeek-V4.1
  by name.
- **SP**: `SP_SUPPORTED_ARCHITECTURES` in `layers/layernorm_sp.py` has Muse Spark, Kimi-K3 and K3.1,
  GLM-5.3-Flash, Qwen4-Exp and Qwen3, but not DeepSeek-V4.1, MiniMax-M3.1 or `GlmMoeDsaForCausalLM`.
  On AMD, Muse Spark's SP needs SM100 kernels (its cookbook page).
- **Linker**, Qwen3.8-Flash-Next: `mem_cache/hybrid_cache/linker_pool_assembler.py` takes a
  full-attention pool beside recurrent state only when it is plain MLA or DSA, and Qwen4-Exp's is QSA.
- **HiSparse**: `validate_hisparse` in `arg_groups/hisparse_hook.py` takes DSA models, DeepSeek-V4 and
  MiniMax-M3 only, so neither Muse Spark nor Qwen3.8-Flash-Next; DeepSeek-V4.1 is refused by
  `validate_deepseek_v41_features`.
- **Unified memory**: `_kv_layer_decls` in `mem_cache/kv_cache_configurator.py` takes hybrid Mamba or
  sliding-window models only and excludes DeepSeek-V4, so not DeepSeek-V4.1, MiniMax-M3.1 or the non-Flash
  GLM-5.3 DSA model. Qwen4-Exp is refused by its model override, GLM-5.3-Flash for its pooled indexer keys
  (`index_kpool` is 4).
- **DCP**, GLM-5.3-Flash: `docs/docs/advanced_features/dcp.mdx` excludes `index_kpool > 1`.
- **MTP and DFlash**: DeepSeek-V4.1 takes DSpark only (`validate_deepseek_v41_features`). MiniMax-M3.1
  (NVFP4) takes DSpark or DFlash only, and DFlash on Blackwell only
  (`arg_groups/model_overrides/minimax_m3.py`).
- **EPD**: the list of architectures in `handle_encoder_disaggregation`
  (`arg_groups/pd_disaggregation_hook.py`) omits DeepSeek-V4.1, Qwen4-Exp and `GlmMoeDsaForCausalLM`.

Notes on single cells, of the same day:

- **Kimi-K3.1 on AMD.** Its PD over MoRI between DCP roles was merged into a day-0 branch and reached
  main with the pull request its cell cites. Main's MI355X nightly runs the TP8 point only: DCP together
  with DFLASH needs a draft backend that ROCm does not have. With `--enable-layernorm-sp`, main accepts
  the flag on MI355X and then hangs under concurrent prefill, which the open pull request in the SP cell
  reports and fixes.
- **DeepSeek-V4.1 HiCache on AMD.** Its cookbook page does not offer HiCache on MI355X: "hierarchical
  cache has not been validated on ROCm for this model yet".
- **LoRA.** No row model had a merged LoRA pull request of its own, and three of the four open ones
  target the `sglang-miles` branches, not main.
- **AMD monokernel.** sglang installs the plugin at a pinned commit, which registers a spec for the six original
  models. sglang's own cookbook or nightly runs it for Muse Spark Open, DeepSeek-V4.1, Kimi-K3.1 and
  Qwen3.8-Flash-Next; for MiniMax-M3.1 and GLM-5.3-Flash only the plugin's tests do.
- **GLM-5.3 Quark MXFP4 / FP8 attention.** On MI355X, [the loader fix](https://github.com/sgl-project/sglang/pull/40776)
  serves this checkpoint. The [measured recipe](https://github.com/sgl-project/sglang/pull/46825)
  runs aggregated serving and EAGLE MTP at TP4/EP4 with HiCache and TP8/EP1 without it.
  [The TP4 update](https://github.com/sgl-project/sglang/pull/50678) adds write-back HiCache and breakable
  prefill graphs; TP8 keeps eager prefill. The [MXFP4 monokernel](https://github.com/sgl-project/sgl-amd-mono/pull/126)
  is in the plugin `32a1220` pinned by the table's sglang commit, despite the older FP8-only cookbook note.
  On NVIDIA, the checkpoint cannot serve with its native FP4 experts: `QuarkW4A4MXFp4MoE` in
  `layers/quantization/quark/schemes/quark_w4a4_mxfp4_moe.py` has no CUDA runner (AITER, gfx950 Gluon or consumer RDNA).
- **Two feature skills are cells of this table**, `dsv41-prefill-cp` (PCP on DeepSeek-V4.1-Flash) and
  `hisparse-v2` (HiSparse V2 on DeepSeek-V4.1), both on `rocm-gfx950`. Both were validated on a branch
  that main does not have, so both cells are ✗, with the open and the closed pull request of those
  branches.

## 6. Not settled

- **Platform.** One table per AMD platform (MI30x, MI35x, MI45x)? The AMD rows are MI35x today.
- **Runs.** A cell turns *available* (`composability.md` §3) only with a passing run on that platform:
  of main, a release or a pull request's head, and judged by which gates? The dashboard records no run
  yet, nor do finished InferPilot runs update it.
- **Rows.** One per checkpoint, or one per family with the checkpoint in the cell's evidence?
- **Combinations.** The second order of work (`composability.md` §1).
- **Table pull requests that wait.** Each scan that read everything and changed a cell proposes its
  table (§4, step 6). Two that started from the same table change the same lines, the time it was
  read at and the cells both found: once one is merged, the other no longer applies and is closed by
  hand. Whether a scan should update, or close, the pull request of the scan before it is not settled.
- **More leads than a scan decides.** A scout has time for about 20 leads, and a scan is given 40. With
  more, no scan reads everything, and none gives a table: the table then moves by hand again (the
  leads read, the cells and `as_of` edited, `save`). A table that is merged while the leads are few
  keeps them few (10 after six days, on 2026-12-01). To have a table carry the leads its scan did not
  decide, as a report's dashboard can (`--previous`), is not built. Nor does a scan that changed no
  cell move the table's time: the leads it decided are listed again until a cell changes.
- **A pull request that left its cell.** One that closed beside another one of its cell is dropped
  from the cell (§3), and a table without it no longer has it read: reopened, it is found again only
  where it would be found new, which a pull request opened before the table was read is not.
