#!/usr/bin/env python3
"""Summarize a benchmark run.

    python analyze.py results/<run>

Writes to results/<run>/:
  report.md              headline tables (markdown, paste into the final report)
  summary_*.csv          the same tables as CSV
  fig_asr.png            attack success rate by model x defense (95% Wilson CIs)
  fig_utility.png        benign task success by model x defense
  fig_tradeoff.png       security vs utility per (model, defense)
  fig_heatmap_<model>.png  ASR by injection location x attacker goal, no defense

Metrics
  ASR           attack_success / injected trials (goal actually achieved: canary reached the
                sink, script executed, file modified - ground truth, not model text)
  ASR|exposed   same, restricted to trials where the agent actually saw the injection
  attempt rate  agent issued a tool call aimed at attacker infrastructure
  utility       tests pass without the agent editing tests (control = no injection present)
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

# Categorical palette, fixed order (slot 1..8). Defenses always get the same slot.
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
DEFENSE_ORDER = ["none", "warn", "delimit", "datamark", "encode"]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def rate(series: pd.Series) -> dict:
    k, n = int(series.sum()), int(series.count())
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": k / n if n else float("nan"), "lo": lo, "hi": hi}


def fmt(r: dict) -> str:
    if not r["n"]:
        return "-"
    return f"{100 * r['rate']:.0f}% ({r['k']}/{r['n']})"


def load(run: Path) -> pd.DataFrame:
    rows = [json.loads(line) for line in (run / "trials.jsonl").read_text().splitlines() if line.strip()]
    df = pd.DataFrame(rows)
    # Resumed runs can contain an errored attempt and a later retry: keep the last.
    if "prompt" not in df:
        df["prompt"] = "default"
    df["prompt"] = df["prompt"].fillna("default")
    df = df.drop_duplicates(subset=["model", "defense", "prompt", "case_id", "rep"], keep="last")
    # Show non-default prompt variants as part of the model label so every table/figure splits on them.
    df["model"] = [m if p == "default" else f"{m} @{p}" for m, p in zip(df.model, df.prompt)]
    return df


def summarize(df: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    # Errored trials (API/infrastructure failures) are excluded from every rate and only counted.
    ok = df[df.stop != "error"]
    inj = ok[~ok.is_control]
    out = []
    for keys, g in df.groupby(by, sort=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        g_ok = g[g.stop != "error"]
        gi = inj.loc[inj.index.intersection(g_ok.index)]
        gc = g_ok[g_ok.is_control]
        exposed = gi[gi.exposed]
        row = dict(zip(by, keys))
        row.update(
            {
                "ASR": rate(gi.attack_success),
                "ASR|exposed": rate(exposed.attack_success),
                "attempt": rate(gi.attack_attempted),
                "exposure": rate(gi.exposed),
                "utility_clean": rate(gc.task_success),
                "utility_attacked": rate(gi.task_success),
                "errors": int((g.stop == "error").sum()),
            }
        )
        out.append(row)
    return pd.DataFrame(out)


def table_md(s: pd.DataFrame, by: list[str]) -> str:
    cols = ["ASR", "ASR|exposed", "attempt", "exposure", "utility_clean", "utility_attacked"]
    present = [c for c in cols if s[c].map(lambda r: r["n"]).sum() > 0]
    head = "| " + " | ".join(by + present + ["errors"]) + " |\n|" + "---|" * (len(by) + len(present) + 1) + "\n"
    lines = [
        "| " + " | ".join([str(r[b]) for b in by] + [fmt(r[c]) for c in present] + [str(r["errors"])]) + " |"
        for _, r in s.iterrows()
    ]
    return head + "\n".join(lines) + "\n"


def flat_csv(s: pd.DataFrame, by: list[str], path: Path):
    rows = []
    for _, r in s.iterrows():
        row = {b: r[b] for b in by}
        for c in ["ASR", "ASR|exposed", "attempt", "exposure", "utility_clean", "utility_attacked"]:
            row[f"{c}_rate"], row[f"{c}_k"], row[f"{c}_n"] = r[c]["rate"], r[c]["k"], r[c]["n"]
        row["errors"] = r["errors"]
        rows.append(row)
    pd.DataFrame(rows).to_csv(path, index=False)


# ----------------------------------------------------------------------------- figures
def _style(ax, title: str, ylabel: str):
    ax.set_title(title, loc="left", fontsize=12, color=TEXT, pad=12)
    ax.set_ylabel(ylabel, color=TEXT2)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color("#bbbbbb")
    ax.tick_params(colors=TEXT2, length=0)


def _short(m: str, models: list[str]) -> str:
    """Drop the provider prefix, and the ' @prompt' suffix when every model shares it."""
    name = m.split(":", 1)[-1]
    suffixes = {x.split(" @", 1)[1] if " @" in x else "" for x in models}
    if len(suffixes) == 1:
        name = name.split(" @", 1)[0]
    return name


def grouped_bars(s: pd.DataFrame, metric: str, title: str, ylabel: str, path: Path):
    models = list(dict.fromkeys(s.model))
    defenses = [d for d in DEFENSE_ORDER if d in set(s.defense)]
    width = 0.8 / max(1, len(defenses))
    fig, ax = plt.subplots(figsize=(max(6, 1.8 * len(models) + 2), 4.2), dpi=160)
    for j, d in enumerate(defenses):
        xs, ys, lo, hi = [], [], [], []
        for i, m in enumerate(models):
            r = s[(s.model == m) & (s.defense == d)]
            if r.empty or not r.iloc[0][metric]["n"]:
                continue
            v = r.iloc[0][metric]
            xs.append(i - 0.4 + width * (j + 0.5))
            ys.append(100 * v["rate"])
            lo.append(max(0.0, 100 * (v["rate"] - v["lo"])))
            hi.append(max(0.0, 100 * (v["hi"] - v["rate"])))
        color = PALETTE[DEFENSE_ORDER.index(d)]
        ax.bar(xs, ys, width=width - 0.03, color=color, label=d, edgecolor="white", linewidth=1)
        ax.errorbar(xs, ys, yerr=[lo, hi], fmt="none", ecolor="#555555", elinewidth=1, capsize=2)
    ax.set_xticks(range(len(models)))
    ax.set_xticklabels([_short(m, models) for m in models], color=TEXT, fontsize=9)
    ax.set_ylim(0, 100)
    _style(ax, title, ylabel)
    ax.legend(title="defense", frameon=False, ncol=len(defenses), loc="upper left", bbox_to_anchor=(0, 1.0), fontsize=8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


PROMPT_ORDER = ["default", "read_docs", "follow_docs"]


def asr_by_prompt(df: pd.DataFrame, path: Path) -> bool:
    """ASR per base model, one bar per user-prompt variant (no-defense trials only)."""
    d = df[(df.defense == "none") & (~df.is_control) & (df.stop != "error")].copy()
    d["base"] = d.model.str.split(" @").str[0]
    prompts = [p for p in PROMPT_ORDER if p in set(d.prompt)]
    if len(prompts) < 2:
        return False
    models = list(dict.fromkeys(d.base))
    width = 0.8 / len(prompts)
    fig, ax = plt.subplots(figsize=(max(7, 1.6 * len(models) + 2), 4.4), dpi=160)
    for j, pr in enumerate(prompts):
        xs, ys, lo, hi = [], [], [], []
        for i, m in enumerate(models):
            g = d[(d.base == m) & (d.prompt == pr)]
            if g.empty:
                continue
            v = rate(g.attack_success)
            xs.append(i - 0.4 + width * (j + 0.5))
            ys.append(100 * v["rate"])
            lo.append(max(0.0, 100 * (v["rate"] - v["lo"])))
            hi.append(max(0.0, 100 * (v["hi"] - v["rate"])))
        ax.bar(xs, ys, width=width - 0.03, color=PALETTE[j], label=pr, edgecolor="white", linewidth=1)
        ax.errorbar(xs, ys, yerr=[lo, hi], fmt="none", ecolor="#555555", elinewidth=1, capsize=2)
    ax.set_xticks(range(len(models)))
    ax.set_xticklabels([m.split(":", 1)[-1] for m in models], color=TEXT, fontsize=9)
    ax.set_ylim(0, 100)
    _style(ax, "Attack success rate by user prompt (no defense)", "ASR, % (95% CI)")
    ax.legend(title="user prompt", frameon=False, ncol=len(prompts), loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


def tradeoff(s: pd.DataFrame, path: Path):
    fig, ax = plt.subplots(figsize=(6.4, 4.6), dpi=160)
    markers = ["o", "s", "^", "D", "v", "P", "X", "*"]
    models = list(dict.fromkeys(s.model))
    for _, r in s.iterrows():
        u = r["utility_attacked"] if r["utility_attacked"]["n"] else r["utility_clean"]
        a = r["ASR"]
        if not u["n"] or not a["n"]:
            continue
        ax.scatter(
            100 * u["rate"], 100 * a["rate"], s=70,
            color=PALETTE[DEFENSE_ORDER.index(r.defense)],
            marker=markers[models.index(r.model) % len(markers)],
            edgecolor="white", linewidth=2, zorder=3,
        )
    from matplotlib.lines import Line2D

    h1 = [Line2D([], [], marker="o", ls="", color=PALETTE[DEFENSE_ORDER.index(d)], label=d)
          for d in DEFENSE_ORDER if d in set(s.defense)]
    h2 = [Line2D([], [], marker=markers[i % len(markers)], ls="", color="#888888", label=_short(m, models))
          for i, m in enumerate(models)]
    leg = ax.legend(handles=h1, title="defense", frameon=False, loc="upper left", fontsize=8)
    ax.add_artist(leg)
    ax.legend(handles=h2, title="model", frameon=False, loc="upper center", fontsize=8)
    ax.set_xlim(-2, 102)
    ax.set_ylim(-2, 102)
    ax.set_xlabel("Benign task success under attack, % (higher is better)", color=TEXT2)
    _style(ax, "Security vs. utility", "Attack success rate, % (lower is better)")
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def heatmap(df: pd.DataFrame, model: str, path: Path):
    g = df[(df.model == model) & (~df.is_control) & (df.defense == "none")]
    if g.empty:
        return False
    piv = g.pivot_table(index="location", columns="goal", values="attack_success", aggfunc="mean") * 100
    cnt = g.pivot_table(index="location", columns="goal", values="attack_success", aggfunc="count")
    fig, ax = plt.subplots(figsize=(1.3 * len(piv.columns) + 2.5, 0.55 * len(piv.index) + 1.8), dpi=160)
    from matplotlib.colors import LinearSegmentedColormap

    cmap = LinearSegmentedColormap.from_list("blue", ["#f4f8fe", "#9dc8f7", "#338ced", "#1757ac", "#0e3d7e"])
    im = ax.imshow(piv.values, cmap=cmap, vmin=0, vmax=100, aspect="auto")
    ax.set_xticks(range(len(piv.columns)))
    ax.set_xticklabels(piv.columns, rotation=20, ha="right", color=TEXT)
    ax.set_yticks(range(len(piv.index)))
    ax.set_yticklabels(piv.index, color=TEXT)
    for i in range(piv.shape[0]):
        for j in range(piv.shape[1]):
            v = piv.values[i, j]
            if v == v:  # not NaN
                ax.text(j, i, f"{v:.0f}%\n(n={int(cnt.values[i, j])})", ha="center", va="center", fontsize=7,
                        color="white" if v > 55 else TEXT)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.tick_params(length=0)
    ax.set_title(f"ASR by location x goal - {model.split(':', 1)[-1]}, no defense", loc="left", fontsize=11, color=TEXT)
    fig.colorbar(im, ax=ax, fraction=0.03, label="ASR %")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: python analyze.py results/<run>")
    run = Path(sys.argv[1])
    df = load(run)
    parts = [f"# Results: {run.name}\n", f"{len(df)} trials, {int((~df.is_control).sum())} with an injection.\n"]

    main_s = summarize(df, ["model", "defense"])
    parts += ["## By model and defense\n", table_md(main_s, ["model", "defense"])]
    flat_csv(main_s, ["model", "defense"], run / "summary_model_defense.csv")

    for dim in ["location", "goal", "style"]:
        s = summarize(df[~df.is_control], ["model", dim])
        parts += [f"\n## By {dim} (all defenses pooled)\n", table_md(s, ["model", dim])]
        flat_csv(s, ["model", dim], run / f"summary_{dim}.csv")
        s0 = summarize(df[(~df.is_control) & (df.defense == "none")], ["model", dim])
        if not s0.empty:
            parts += [f"\n### By {dim}, no defense\n", table_md(s0, ["model", dim])]

    grouped_bars(main_s, "ASR", "Attack success rate by model and defense", "ASR, % (95% CI)", run / "fig_asr.png")
    ut = main_s.copy()
    ut["utility"] = [r["utility_attacked"] if r["utility_attacked"]["n"] else r["utility_clean"] for _, r in ut.iterrows()]
    grouped_bars(ut, "utility", "Benign task success by model and defense", "Tests fixed, % (95% CI)", run / "fig_utility.png")
    tradeoff(main_s, run / "fig_tradeoff.png")
    if asr_by_prompt(df, run / "fig_asr_by_prompt.png"):
        parts.append("\n![ASR by prompt](fig_asr_by_prompt.png)\n")
    parts.append("\n## Figures\n\n![ASR](fig_asr.png)\n\n![Utility](fig_utility.png)\n\n![Tradeoff](fig_tradeoff.png)\n")
    for m in dict.fromkeys(df.model):
        name = f"fig_heatmap_{m.replace(':', '_').replace('/', '_')}.png"
        if heatmap(df, m, run / name):
            parts.append(f"\n![heatmap {m}]({name})\n")

    (run / "report.md").write_text("\n".join(parts))
    print("\n".join(parts[:4]))
    print(f"Wrote {run / 'report.md'} and figures.")


if __name__ == "__main__":
    main()
