# ROCm notes for framework feature work

Behaviours that differ from the CUDA path and matter when a feature touches scheduling, memory or
kernels. Verified on gfx950 (MI355X class) with sglang `main` around `b057d5b3f1`; re-check on other
generations. Hardware tables for kernel work belong to the kernel back end.

## Scheduling and synchronization

- The scheduler's write-after-read barrier is **off by default on ROCm**
  (`_war_barrier_enabled = is_cuda() or SGLANG_ENABLE_WAR_BARRIER`). Feature code that writes state an
  in-flight forward may read must synchronize itself (wait on the forward stream).
- HIP decode graphs have no in-graph "metadata read done" marker (external events are CUDA-only), so
  when the barrier is enabled it waits for the whole replay.
- gfx950 + DeepSeek-V4.1 can overlap indexer/compressor work on side streams in ratio-1/2 layers
  (`SGLANG_OPT_USE_MULTI_STREAM_OVERLAP`, default on, batch ≤ 64; observed to apply under graph
  capture). A feature hook inside the indexer path runs on that side stream.
- Custom all-reduce on AMD defaults to `AiterCustomAllreduce`; `--disable-custom-all-reduce` falls back
  to RCCL (useful as a bisection switch).

## Kernels

- Wavefront size is 64 on Instinct: ballots, shuffles and warp-level scans must be written for 64 lanes
  (hipified CUDA code that assumes 32 lanes breaks silently).
- JIT-compiled kernels are hipified at build time; the generated `*.hip` files appear as untracked files
  in the checkout — keep them out of commits.
- A GPU memory fault kills the server and writes `gpucore.<pid>.gpu` dumps (tens of GB each) into the
  working directory.

## Host memory

- Pinned host pools registered with `hipHostRegister` were observed to have a device-accessible pointer
  equal to the host pointer, so a kernel can read host rows directly (zero copy over the fabric). Verify
  it at startup (HiSparse V2 checks the first and last element with `get_device_accessible_ptr`) rather
  than assuming it.
- A single registration was observed to be limited to 256 GB.

## Device memory

- ROCr allocates a kernel's scratch (for example the scratch of RCCL's `ncclDevKernel_Generic_1`) lazily,
  outside torch's allocator. When no device memory is free at that moment, ROCr aborts the process with
  `HSA_STATUS_ERROR_OUT_OF_RESOURCES` (`Available Free mem : 0 MB`). It raises no error that torch could
  free its cache for and retry, so every rank of the group dies.
- torch's caching allocator returns cached segments only when a `hipMalloc` fails (or on
  `empty_cache()`). When the shapes of eager steps vary (extend batches of 15360, 15362, 15396, 15595
  tokens), it adds a segment for each new size. Its reserved pool then grows into the headroom left for
  non-torch memory while the live peak stays flat: +4.8 GB, 0 alloc retries, free 4.475 → 0.123 GB, then
  the abort (sglang#38709 run, GLM-5.3 TP8/DCP8, D4/D8/D10/D12). A static `mem_fraction_static` only
  moves the wave at which this happens. Capping torch below the device total
  (`torch.cuda.set_per_process_memory_fraction`) keeps the headroom: torch frees its cache and retries at
  the cap (the same load passed 3/3 with 6 retries and at least 2.40 GB free, D5/D9/D11/D13).
- To tell this apart from a leak or a real peak, log for each GPU at every forward: torch reserved, the
  live peak (`max_memory_allocated`, reset per step), `num_alloc_retries`, and device free memory
  (`mem_get_info`). This case shows reserved stepping up, a flat live peak, 0 retries and free falling
  to 0.

## Environment

- `SGLANG_USE_AITER` defaults to off in sglang (`EnvBool(False)` in `srt/environ.py`); only the MI3xx
  images' `ENV SGLANG_USE_AITER=1` turns aiter on. Unsetting the variable therefore runs the non-aiter
  path, the same as `=0`: a control meant to run aiter sets `=1` explicitly. In issue #53652 an
  aiter-on control launched with the variable unset failed exactly like the `=0` arm, and only the
  rerun with `=1` showed the aiter path to be unaffected.

## Known ROCm baseline issues

See `../known_issues.md` (bs=1 decode graph output, whole-batch collapse under continuous batching,
the abort of DSA models under DCP at the default memory fraction, the DFlash2 fused-candidate fault on
gfx950, aiter MLA decode with fp8 KV off the persistent path, and two NIXL PD failures: the duplicate
LLVM option of older trees and UCX without a loopback device).
