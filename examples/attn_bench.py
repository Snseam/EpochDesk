"""Dao et al. 2022 (arXiv 2205.14135) style IO study on T4: naive attention vs PyTorch SDPA backends."""
import argparse
import sys
import time
from pathlib import Path

import torch
from torch.nn.attention import SDPBackend, sdpa_kernel
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import research_sdk as rs  # noqa: E402

B, H, D = 4, 16, 64
SEQS = [512, 1024, 2048, 4096, 8192, 16384]
IMPLS = ["naive", "sdpa_math", "sdpa_mem_efficient"]


def naive_attention(q, k, v):
    scores = torch.matmul(q, k.transpose(-2, -1)) * (q.shape[-1] ** -0.5)
    return torch.matmul(torch.softmax(scores, dim=-1), v)


def make_fn(impl):
    if impl == "naive":
        return naive_attention
    backend = SDPBackend.MATH if impl == "sdpa_math" else SDPBackend.EFFICIENT_ATTENTION

    def fn(q, k, v):
        with sdpa_kernel(backend):
            return F.scaled_dot_product_attention(q, k, v)

    return fn


def bench(fn, seq, iters):
    q, k, v = (torch.randn(B, H, seq, D, device="cuda", dtype=torch.float16) for _ in range(3))
    for _ in range(3):
        fn(q, k, v)
    torch.cuda.synchronize()
    torch.cuda.reset_peak_memory_stats()
    times = []
    for _ in range(iters):
        start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
        start.record()
        fn(q, k, v)
        end.record()
        torch.cuda.synchronize()
        times.append(start.elapsed_time(end))
    return times, torch.cuda.max_memory_allocated() / 1e9


def percentile(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def profile_html(fn, seq):
    q, k, v = (torch.randn(B, H, seq, D, device="cuda", dtype=torch.float16) for _ in range(3))
    acts = [torch.profiler.ProfilerActivity.CPU, torch.profiler.ProfilerActivity.CUDA]
    with torch.profiler.profile(activities=acts) as prof:
        for _ in range(5):
            fn(q, k, v)
        torch.cuda.synchronize()
    table = prof.key_averages().table(sort_by="cuda_time_total", row_limit=15)
    return f"<html><body><h3>torch.profiler: seq={seq}, B={B}, H={H}, D={D}, fp16</h3><pre>{table}</pre></body></html>"


def run_one(impl, seq, idea):
    cfg = {"impl": impl, "seq": seq, "batch": B, "heads": H, "head_dim": D, "dtype": "fp16", "causal": False}
    run = rs.init(project="attention-io", name=f"{impl}-{seq}", domain="sys", group=impl, idea_id=idea,
                  config=cfg, tags=["attention", "dao2022"])
    iters = 30 if seq <= 4096 else 10
    try:
        times, vram = bench(make_fn(impl), seq, iters)
    except torch.OutOfMemoryError:
        torch.cuda.empty_cache()
        run.finish(status="crash", summary=f"OOM at seq={seq}: the S x S score matrix does not fit in T4 memory")
        print(f"{impl} {seq} OOM", flush=True)
        return
    for i, t in enumerate(times):
        run.log({"sys/latency_ms": t}, step=i)
    p50 = percentile(times, 50)
    tokens = B * seq
    run.log({"latency_p50_ms": p50, "latency_p95_ms": percentile(times, 95), "latency_p99_ms": percentile(times, 99),
             "throughput_tok_s": tokens / (p50 / 1000), "vram_gb": vram}, step=iters)
    if impl == "sdpa_mem_efficient" and seq == 4096:
        run.log_html("profile_mem_efficient_4096.html", profile_html(make_fn(impl), seq), title="Profiler mem-efficient seq=4096")
    run.finish(summary=f"p50 {p50:.2f} ms, peak {vram:.2f} GB")
    print(f"{impl} {seq} p50={p50:.2f}ms vram={vram:.2f}GB", flush=True)
    torch.cuda.empty_cache()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", default="")
    a = ap.parse_args()
    if not torch.cuda.is_available():
        sys.exit("This example needs a CUDA GPU. Run it on Colab with examples/colab.sh (see GETTING_STARTED.md).")
    torch.manual_seed(0)
    for seq in SEQS:
        for impl in IMPLS:
            run_one(impl, seq, a.idea)
        time.sleep(0.5)


if __name__ == "__main__":
    main()
