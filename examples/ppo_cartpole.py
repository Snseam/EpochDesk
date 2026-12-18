"""Schulman et al. 2017 (arXiv 1707.06347) clipped surrogate ablation on CartPole-v1, CleanRL-style PPO."""
import argparse
import sys
import time
from pathlib import Path

import gymnasium as gym
import numpy as np
import torch
import torch.nn as nn
from torch.distributions import Categorical
from torch.utils.tensorboard import SummaryWriter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import research_sdk as rs  # noqa: E402


def layer(n_in, n_out, std=2 ** 0.5):
    m = nn.Linear(n_in, n_out)
    nn.init.orthogonal_(m.weight, std)
    nn.init.constant_(m.bias, 0.0)
    return m


class Agent(nn.Module):
    def __init__(self, obs_dim, n_act):
        super().__init__()
        self.critic = nn.Sequential(layer(obs_dim, 64), nn.Tanh(), layer(64, 64), nn.Tanh(), layer(64, 1, 1.0))
        self.actor = nn.Sequential(layer(obs_dim, 64), nn.Tanh(), layer(64, 64), nn.Tanh(), layer(64, n_act, 0.01))

    def act(self, x, action=None):
        dist = Categorical(logits=self.actor(x))
        action = dist.sample() if action is None else action
        return action, dist.log_prob(action), dist.entropy(), self.critic(x).squeeze(-1)


def gae(rewards, values, dones, next_value, next_done, gamma=0.99, lam=0.95):
    adv = torch.zeros_like(rewards)
    last = 0
    for t in reversed(range(rewards.shape[0])):
        nonterm = 1.0 - (next_done if t == rewards.shape[0] - 1 else dones[t + 1])
        nv = next_value if t == rewards.shape[0] - 1 else values[t + 1]
        delta = rewards[t] + gamma * nv * nonterm - values[t]
        adv[t] = last = delta + gamma * lam * nonterm * last
    return adv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clip", type=float, default=0.2, help="<=0 disables clipping (unclipped surrogate)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--total-steps", type=int, default=150_000)
    ap.add_argument("--idea", default="")
    a = ap.parse_args()
    torch.set_num_threads(1)
    np.random.seed(a.seed)
    torch.manual_seed(a.seed)
    n_env, n_steps, epochs, n_mb = 4, 128, 10, 4
    label = f"clip{a.clip}" if a.clip > 0 else "noclip"
    cfg = {"clip_coef": a.clip, "seed": a.seed, "num_envs": n_env, "num_steps": n_steps, "update_epochs": epochs,
           "num_minibatches": n_mb, "lr": 2.5e-4, "gamma": 0.99, "gae_lambda": 0.95, "total_steps": a.total_steps}
    run = rs.init(project="ppo-clip", name=f"ppo-{label}_s{a.seed}", domain="rl", group=f"ppo-{label}",
                  idea_id=a.idea, config=cfg, tags=["cartpole", "schulman2017"])
    tb = SummaryWriter(str(HERE / "runs" / "tb" / f"ppo-{label}_s{a.seed}"))
    envs = gym.vector.SyncVectorEnv([lambda: gym.wrappers.RecordEpisodeStatistics(gym.make("CartPole-v1")) for _ in range(n_env)])
    agent = Agent(4, 2)
    opt = torch.optim.Adam(agent.parameters(), lr=2.5e-4, eps=1e-5)
    obs_np, _ = envs.reset(seed=a.seed)
    obs, done = torch.tensor(obs_np, dtype=torch.float32), torch.zeros(n_env)
    buf = {k: torch.zeros((n_steps, n_env)) for k in ("logp", "rew", "done", "val", "act")}
    buf_obs = torch.zeros((n_steps, n_env, 4))
    global_step, t0, recent = 0, time.time(), []
    for update in range(a.total_steps // (n_env * n_steps)):
        opt.param_groups[0]["lr"] = 2.5e-4 * (1 - update / (a.total_steps // (n_env * n_steps)))
        for t in range(n_steps):
            global_step += n_env
            buf_obs[t], buf["done"][t] = obs, done
            with torch.no_grad():
                act, logp, _, val = agent.act(obs)
            buf["act"][t], buf["logp"][t], buf["val"][t] = act, logp, val
            obs_np, rew, term, trunc, info = envs.step(act.numpy())
            buf["rew"][t] = torch.tensor(rew, dtype=torch.float32)
            obs, done = torch.tensor(obs_np, dtype=torch.float32), torch.tensor(np.logical_or(term, trunc), dtype=torch.float32)
            if "episode" in info:
                for r, ok in zip(info["episode"]["r"], info["_episode"], strict=True):
                    if ok:
                        recent.append(float(r))
                        tb.add_scalar("charts/episodic_return", float(r), global_step)
        with torch.no_grad():
            next_val = agent.critic(obs).squeeze(-1)
        adv = gae(buf["rew"], buf["val"], buf["done"], next_val, done)
        ret = adv + buf["val"]
        b_obs, b_act, b_logp = buf_obs.reshape(-1, 4), buf["act"].reshape(-1), buf["logp"].reshape(-1)
        b_adv, b_ret = adv.reshape(-1), ret.reshape(-1)
        clipfracs, idx = [], np.arange(n_env * n_steps)
        for _ in range(epochs):
            np.random.shuffle(idx)
            for mb in np.array_split(idx, n_mb):
                _, newlogp, ent, newval = agent.act(b_obs[mb], b_act[mb].long())
                ratio = (newlogp - b_logp[mb]).exp()
                mb_adv = (b_adv[mb] - b_adv[mb].mean()) / (b_adv[mb].std() + 1e-8)
                if a.clip > 0:
                    pg = torch.max(-mb_adv * ratio, -mb_adv * ratio.clamp(1 - a.clip, 1 + a.clip)).mean()
                    clipfracs.append(((ratio - 1).abs() > a.clip).float().mean().item())
                else:
                    pg = (-mb_adv * ratio).mean()
                v_loss = 0.5 * ((newval - b_ret[mb]) ** 2).mean()
                loss = pg - 0.01 * ent.mean() + 0.5 * v_loss
                opt.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(agent.parameters(), 0.5)
                opt.step()
            approx_kl = ((ratio - 1) - (newlogp - b_logp[mb])).mean().item()
        ep_ret = float(np.mean(recent[-20:])) if recent else 0.0
        run.log({"reward/total": ep_ret, "loss/policy": pg.item(), "loss/value": v_loss.item(), "loss/entropy": ent.mean().item(),
                 "charts/approx_kl": approx_kl, "charts/clipfrac": float(np.mean(clipfracs)) if clipfracs else 0.0,
                 "perf/sps": global_step / (time.time() - t0)}, step=update + 1, env_step=global_step)
        tb.add_scalar("losses/approx_kl", approx_kl, global_step)
    tb.close()
    final = float(np.mean(recent[-50:])) if recent else 0.0
    run.finish(summary=f"final mean return (last 50 eps) {final:.1f}")


if __name__ == "__main__":
    main()
