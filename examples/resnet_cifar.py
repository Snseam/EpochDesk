"""He et al. 2016 (arXiv 1512.03385) CIFAR-10 degradation study: plain-N vs ResNet-N (option-A shortcuts)."""
import argparse
import sys
import time
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import research_sdk as rs  # noqa: E402

MEAN = torch.tensor([0.4914, 0.4822, 0.4465]).view(1, 3, 1, 1)
STD = torch.tensor([0.2470, 0.2435, 0.2616]).view(1, 3, 1, 1)
CLASSES = ["plane", "car", "bird", "cat", "deer", "dog", "frog", "horse", "ship", "truck"]


class Block(nn.Module):
    def __init__(self, cin, cout, stride, residual):
        super().__init__()
        self.conv1 = nn.Conv2d(cin, cout, 3, stride, 1, bias=False)
        self.bn1 = nn.BatchNorm2d(cout)
        self.conv2 = nn.Conv2d(cout, cout, 3, 1, 1, bias=False)
        self.bn2 = nn.BatchNorm2d(cout)
        self.residual = residual
        self.pad = (cout - cin) // 2 if stride != 1 or cin != cout else 0
        self.stride = stride

    def forward(self, x):
        out = F.relu(self.bn1(self.conv1(x)))
        out = self.bn2(self.conv2(out))
        if self.residual:
            sc = x[:, :, :: self.stride, :: self.stride] if self.stride != 1 else x
            if self.pad:
                sc = F.pad(sc, (0, 0, 0, 0, self.pad, self.pad))
            out = out + sc
        return F.relu(out)


class Net(nn.Module):
    def __init__(self, depth, residual):
        super().__init__()
        n = (depth - 2) // 6
        self.stem = nn.Sequential(nn.Conv2d(3, 16, 3, 1, 1, bias=False), nn.BatchNorm2d(16), nn.ReLU())
        layers, cin = [], 16
        for cout, stride in ((16, 1), (32, 2), (64, 2)):
            for i in range(n):
                layers.append(Block(cin, cout, stride if i == 0 else 1, residual))
                cin = cout
        self.body = nn.Sequential(*layers)
        self.fc = nn.Linear(64, 10)

    def forward(self, x):
        x = self.body(self.stem(x))
        return self.fc(F.adaptive_avg_pool2d(x, 1).flatten(1))


CACHE = HERE / "data" / "cifar10_uint8.pt"


def build_cache():
    import numpy as np
    from datasets import load_dataset

    ds = load_dataset("uoft-cs/cifar10")
    pack = {}
    for split in ("train", "test"):
        imgs = np.stack([np.asarray(im, dtype=np.uint8) for im in ds[split]["img"]])
        pack[split] = (torch.from_numpy(imgs).permute(0, 3, 1, 2).contiguous(), torch.tensor(ds[split]["label"]))
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    torch.save(pack, CACHE)
    print(f"saved CIFAR-10 cache to {CACHE}", flush=True)


def load_cifar(dev):
    if not CACHE.is_file():
        sys.exit(f"CIFAR-10 cache not found at {CACHE}. Build it once with: python {Path(__file__).name} --build-cache")
    pack = torch.load(CACHE)
    (xtr, ytr), (xte, yte) = pack["train"], pack["test"]
    return xtr.to(dev), ytr.to(dev), xte.to(dev), yte.to(dev)


def normalize(xb):
    return ((xb.float() / 255.0) - MEAN.to(xb.device)) / STD.to(xb.device)


def augment(xb):
    b = xb.shape[0]
    padded = F.pad(xb, (4, 4, 4, 4))
    ox = torch.randint(0, 9, (b,), device=xb.device)
    oy = torch.randint(0, 9, (b,), device=xb.device)
    ar = torch.arange(32, device=xb.device)
    rows = (oy[:, None] + ar)[:, :, None].expand(b, 32, 32)
    cols = (ox[:, None] + ar)[:, None, :].expand(b, 32, 32)
    idx = torch.arange(b, device=xb.device)[:, None, None].expand(b, 32, 32)
    out = padded.permute(0, 2, 3, 1)[idx, rows, cols].permute(0, 3, 1, 2)
    flip = torch.rand(b, device=xb.device) < 0.5
    out[flip] = out[flip].flip(3)
    return out


@torch.no_grad()
def evaluate(model, x, y):
    model.eval()
    correct, confusion = 0, torch.zeros(10, 10, dtype=torch.long, device=x.device)
    for i in range(0, x.shape[0], 1000):
        with torch.autocast("cuda", dtype=torch.float16):
            pred = model(normalize(x[i : i + 1000]).contiguous(memory_format=torch.channels_last)).argmax(1)
        correct += (pred == y[i : i + 1000]).sum().item()
        confusion.index_put_((y[i : i + 1000], pred), torch.ones_like(pred), accumulate=True)
    model.train()
    return correct / x.shape[0], confusion.cpu()


def confusion_html(name, conf):
    per_class = (conf.diag().float() / conf.sum(1).float()).tolist()
    rows = "".join(
        f"<tr><th>{CLASSES[i]}</th>" + "".join(f"<td>{int(v)}</td>" for v in conf[i].tolist()) + f"<td>{per_class[i]:.3f}</td></tr>"
        for i in range(10)
    )
    head = "".join(f"<th>{c}</th>" for c in CLASSES)
    return (
        f"<html><body style='font-family:system-ui'><h3>{name}: confusion matrix (rows = true)</h3>"
        f"<table border=1 cellpadding=4><tr><th></th>{head}<th>acc</th></tr>{rows}</table></body></html>"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", choices=["plain", "resnet"], default="resnet")
    ap.add_argument("--depth", type=int, default=20)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--idea", default="")
    ap.add_argument("--status", default="done")
    ap.add_argument("--build-cache", action="store_true")
    a = ap.parse_args()
    if a.build_cache:
        build_cache()
        return
    if not torch.cuda.is_available():
        sys.exit("This example needs a CUDA GPU. Run it on Colab with examples/colab.sh (see GETTING_STARTED.md).")
    torch.manual_seed(a.seed)
    dev = "cuda"
    cfg = {"arch": a.arch, "depth": a.depth, "epochs": a.epochs, "seed": a.seed, "batch_size": 128,
           "lr": 0.1, "momentum": 0.9, "weight_decay": 1e-4, "shortcut": "A", "amp": "fp16"}
    run = rs.init(project="resnet-degradation", name=f"{a.arch}-{a.depth}_s{a.seed}", domain="cv",
                  group=f"{a.arch}-{a.depth}", idea_id=a.idea, config=cfg, tags=["cifar10", "he2016"])
    xtr, ytr, xte, yte = load_cifar(dev)
    model = Net(a.depth, a.arch == "resnet").to(dev).to(memory_format=torch.channels_last)
    opt = torch.optim.SGD(model.parameters(), lr=0.1, momentum=0.9, weight_decay=1e-4, nesterov=False)
    sched = torch.optim.lr_scheduler.MultiStepLR(opt, [a.epochs // 2, a.epochs * 3 // 4], 0.1)
    scaler = torch.amp.GradScaler()
    step, n = 0, xtr.shape[0]
    for ep in range(a.epochs):
        t0, perm = time.time(), torch.randperm(n, device=dev)
        tr_correct, tr_loss_sum = 0, 0.0
        for i in range(0, n, 128):
            idx = perm[i : i + 128]
            xb = normalize(augment(xtr[idx])).contiguous(memory_format=torch.channels_last)
            with torch.autocast("cuda", dtype=torch.float16):
                logits = model(xb)
                loss = F.cross_entropy(logits, ytr[idx])
            opt.zero_grad(set_to_none=True)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            step += 1
            tr_correct += (logits.argmax(1) == ytr[idx]).sum().item()
            tr_loss_sum += loss.item() * idx.shape[0]
            if step % 50 == 0:
                run.log({"train/loss": loss.item()}, step=step, epoch=ep + i / n)
        sched.step()
        val_acc, conf = evaluate(model, xte, yte)
        dt = time.time() - t0
        run.log({"train/err": 1 - tr_correct / n, "train/loss_epoch": tr_loss_sum / n, "val/err": 1 - val_acc,
                 "val/acc": val_acc, "lr": opt.param_groups[0]["lr"], "perf/img_per_s": n / dt},
                step=step, epoch=ep + 1)
        print(f"epoch {ep + 1} train_err={1 - tr_correct / n:.4f} val_err={1 - val_acc:.4f} {dt:.1f}s", flush=True)
    run.log_benchmark("cifar10", {"top1_err": 1 - val_acc, "train_err": 1 - tr_correct / n})
    run.log_html(f"confusion_{a.arch}{a.depth}_s{a.seed}.html", confusion_html(run.id, conf), title=f"Confusion {a.arch}-{a.depth}")
    run.finish(status=a.status, summary=f"top1 err {1 - val_acc:.4f}, train err {1 - tr_correct / n:.4f} after {a.epochs} ep")


if __name__ == "__main__":
    main()
