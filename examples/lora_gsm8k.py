"""Hu et al. 2021 (arXiv 2106.09685) LoRA rank study: Qwen2.5-0.5B SFT on GSM8K, greedy eval on 200 test questions."""
import argparse
import re
import sys
import time
from pathlib import Path

import torch
from datasets import load_dataset
from transformers import AutoModelForCausalLM, AutoTokenizer

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import research_sdk as rs  # noqa: E402

MODEL = "Qwen/Qwen2.5-0.5B"
NUM_RE = re.compile(r"-?\d[\d,]*\.?\d*")
ANSWER_IS_RE = re.compile(r"answer is\s*:?\s*\$?(-?[\d,]*\.?\d+)", re.IGNORECASE)
STOP_MARKERS = ("\nQuestion:", "[Question]")


def prompt_of(question):
    return f"Question: {question}\nAnswer:"


def gold_of(answer):
    return answer.split("####")[-1].strip().replace(",", "")


def cut_at_stop(text):
    for marker in STOP_MARKERS:
        text = text.split(marker)[0]
    return text


def extract(text):
    text = cut_at_stop(text)
    if "####" in text:
        tail = text.split("####")[-1]
        m = NUM_RE.search(tail)
        if m:
            return m.group(0).replace(",", "").rstrip(".")
    m = ANSWER_IS_RE.search(text)
    if m:
        return m.group(1).replace(",", "")
    nums = NUM_RE.findall(text)
    return nums[-1].replace(",", "").rstrip(".") if nums else ""


def same_number(a, b):
    try:
        return abs(float(a) - float(b)) < 1e-6
    except ValueError:
        return False


def build_batch(tok, rows, max_len):
    texts = [prompt_of(r["question"]) + " " + r["answer"] + tok.eos_token for r in rows]
    enc = tok(texts, return_tensors="pt", padding=True, truncation=True, max_length=max_len)
    labels = enc["input_ids"].clone()
    labels[enc["attention_mask"] == 0] = -100
    for i, r in enumerate(rows):
        n_prompt = len(tok(prompt_of(r["question"]))["input_ids"])
        labels[i, :n_prompt] = -100
    return enc, labels


def train(model, tok, run, a):
    ds = load_dataset("openai/gsm8k", "main", split="train").shuffle(seed=a.seed)
    params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=a.lr, weight_decay=0.0)
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1.0, (s + 1) / 20) * max(0.0, 1 - s / a.steps))
    scaler = torch.amp.GradScaler()
    model.train()
    tok.padding_side = "right"
    t0, seen = time.time(), 0
    for step in range(a.steps):
        rows = [ds[(step * a.batch + j) % len(ds)] for j in range(a.batch)]
        enc, labels = build_batch(tok, rows, 384)
        enc, labels = enc.to("cuda"), labels.to("cuda")
        with torch.autocast("cuda", dtype=torch.float16):
            loss = model(**enc, labels=labels).loss
        opt.zero_grad(set_to_none=True)
        scaler.scale(loss).backward()
        scaler.unscale_(opt)
        torch.nn.utils.clip_grad_norm_(params, 1.0)
        scaler.step(opt)
        scaler.update()
        sched.step()
        seen += int(enc["attention_mask"].sum())
        if step % 10 == 0 or step == a.steps - 1:
            run.log({"train/loss": loss.item(), "lr": sched.get_last_lr()[0],
                     "perf/tokens_per_s": seen / (time.time() - t0)}, step=step)


@torch.no_grad()
def evaluate(model, tok, run, n, step):
    test = load_dataset("openai/gsm8k", "main", split="test").select(range(n))
    model.eval()
    tok.padding_side = "left"
    correct = 0
    for i in range(0, n, 32):
        rows = [test[j] for j in range(i, min(n, i + 32))]
        enc = tok([prompt_of(r["question"]) for r in rows], return_tensors="pt", padding=True).to("cuda")
        out = model.generate(**enc, max_new_tokens=256, do_sample=False, pad_token_id=tok.pad_token_id)
        texts = tok.batch_decode(out[:, enc["input_ids"].shape[1]:], skip_special_tokens=True)
        for j, (r, text) in enumerate(zip(rows, texts, strict=True)):
            ok = same_number(extract(text), gold_of(r["answer"]))
            correct += ok
            run.log_sample(sample_key=f"q_{i + j:03d}", prompt=r["question"], output=cut_at_stop(text).strip(),
                           score=1.0 if ok else 0.0, step=step, tags=[f"gold={gold_of(r['answer'])}"])
        print(f"eval {i + len(rows)}/{n} acc so far {correct / (i + len(rows)):.3f}", flush=True)
    return correct / n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rank", type=int, default=0, help="0 = no fine-tuning (baseline)")
    ap.add_argument("--steps", type=int, default=300)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--eval-n", type=int, default=200)
    ap.add_argument("--idea", default="")
    a = ap.parse_args()
    if not torch.cuda.is_available():
        sys.exit("This example needs a CUDA GPU. Run it on Colab with examples/colab.sh (see GETTING_STARTED.md).")
    torch.manual_seed(a.seed)
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForCausalLM.from_pretrained(MODEL, dtype=torch.float32).to("cuda")
    total = sum(p.numel() for p in model.parameters())
    trainable = 0
    if a.rank:
        from peft import LoraConfig, get_peft_model

        lcfg = LoraConfig(r=a.rank, lora_alpha=2 * a.rank, lora_dropout=0.05, task_type="CAUSAL_LM",
                          target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])
        model = get_peft_model(model, lcfg)
        trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    name = f"lora-r{a.rank}_s{a.seed}" if a.rank else "base-zeroshot"
    cfg = {"model": MODEL, "rank": a.rank, "alpha": 2 * a.rank, "steps": a.steps if a.rank else 0, "batch": a.batch,
           "lr": a.lr, "seed": a.seed, "eval_n": a.eval_n, "trainable_params": trainable,
           "trainable_pct": round(100 * trainable / total, 3), "amp": "fp16"}
    run = rs.init(project="lora-gsm8k", name=name, domain="llm", group=f"lora-r{a.rank}" if a.rank else "base",
                  idea_id=a.idea, config=cfg, tags=["gsm8k", "lora", "hu2021"])
    if a.rank:
        train(model, tok, run, a)
    final_step = a.steps if a.rank else 0
    acc = evaluate(model, tok, run, a.eval_n, final_step)
    run.log({"eval/gsm8k_acc": acc}, step=final_step)
    run.log_benchmark("gsm8k", {"acc": acc})
    status = "done" if a.rank else "baseline"
    run.finish(status=status, summary=f"GSM8K acc {acc:.3f} on {a.eval_n} test questions (greedy)")


if __name__ == "__main__":
    main()
