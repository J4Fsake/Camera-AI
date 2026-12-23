#!/usr/bin/env python
"""Offline evaluation of the face-recognition stack (P3-2): threshold, gallery strategy, quality filter.

Uses the *real* models of the server (``FaceEngine``: RetinaFace + ArcFace) on the public LFW dataset
("Labeled Faces in the Wild", funneled version, downloaded by scikit-learn into ``--cache-dir``, never
into git) and simulates the production situation: a small gallery of enrolled people (``--gallery-k``
clean photos each, like an upload) is matched against live "probes" that are either clean or degraded
the way CCTV frames are (random down-scaling + blur), including people who are NOT enrolled
(impostors: what the intrusion alert must not misname).

Protocol (open-set identification, same decision rule as ``FaceWorker``):
  * every trial enrols ``--enrolled`` random people with >= gallery_k+1 detectable photos;
  * a genuine probe is correct when the best-scoring enrolled person is the true one AND score >= t;
  * an impostor probe (person not enrolled) is a false accept when its best score >= t;
  * ``FAR(t)`` / ``FRR(t)`` are pooled over ``--trials`` trials (same seeds for every strategy/variant).
  * track level: 3 independent probes of one person vote with the 2-of-3 rule of ``IdentityPolicy``.

Outputs: ROC + score-histogram + quality-filter PNGs (curves only, no faces) in ``--out-dir`` and a JSON
with every number (``--results-json``). Extraction of embeddings is cached (``--cache-dir``) so re-runs
that only change the evaluation take seconds.

    python tools/bench/face_eval.py                       # full run, writes docs/img/face_*.png
    python tools/bench/face_eval.py --max-images 300      # quick smoke test
    python tools/bench/face_eval.py --local-dir CameraServer/storage/known_faces   # aggregate-only sanity

Needs ``tools/bench/requirements.txt`` + the CameraServer requirements. Set ``PYTHONUTF8=1`` on Windows.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

np.seterr(all="ignore")  # empty quality-filter selections give NaN rows on purpose
warnings.filterwarnings("ignore", category=RuntimeWarning)

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "CameraServer"))
# The face modules read `settings` lazily for the ORT thread count; give it harmless dummies so no .env is needed.
os.environ.setdefault("SUPABASE_URL", "http://localhost")
os.environ.setdefault("SUPABASE_KEY", "unused-by-face-eval")
os.environ.setdefault("FACE_ORT_THREADS", "2")

STRATEGIES = ("max", "mean", "top2")
VARIANTS = ("clean", "degraded")
THRESHOLDS = np.round(np.arange(-0.2, 1.0001, 0.005), 3)
SEED = 0


# ======================================================================
# Dataset + feature extraction
# ======================================================================
def lfw_index(cache_dir: Path) -> tuple[list[Path], np.ndarray, list[str]]:
    """LFW (funneled) image paths of every person with >= 2 photos, integer labels, names."""
    from sklearn.datasets._lfw import _check_fetch_lfw

    _check_fetch_lfw(data_home=str(cache_dir), funneled=True, download_if_missing=True)
    root = cache_dir / "lfw_home" / "lfw_funneled"
    people = sorted(p for p in root.iterdir() if p.is_dir())
    paths: list[Path] = []
    labels: list[int] = []
    names: list[str] = []
    for person in people:
        imgs = sorted(person.glob("*.jpg"))
        if len(imgs) < 2:
            continue
        names.append(person.name)
        paths.extend(imgs)
        labels.extend([len(names) - 1] * len(imgs))
    return paths, np.asarray(labels, dtype=np.int64), names


def degrade(img: np.ndarray, scale: float, sigma: float, jpeg_q: int) -> np.ndarray:
    """Cheap-CCTV look: defocus blur, down-scaling (the face gets ~12-70 px) and JPEG artefacts."""
    import cv2

    if sigma > 0:
        img = cv2.GaussianBlur(img, (0, 0), sigma)
    h, w = img.shape[:2]
    img = cv2.resize(img, (max(8, round(w * scale)), max(8, round(h * scale))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_q)])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else img


def analyse(engine, img: np.ndarray) -> dict | None:
    from app.ai.recognizers import face_quality

    face = engine.detect_largest(img)
    if face is None:
        return None
    q = face_quality.assess(img, face.bbox, face.landmarks)
    return {
        "emb": engine.embed(img, face.landmarks),
        "size": q.size_px,
        "sharp": q.sharpness,
        "yaw": q.yaw_ratio,
        "det": face.score,
    }


FEATURE_VERSION = "v2"  # bump when degrade() or the stored features change


def extract(paths: list[Path], cache_dir: Path, seed: int, workers: int) -> dict[str, np.ndarray]:
    """Per image and per variant: detected flag, embedding, face size, sharpness, yaw, detector score.

    Each variant is cached in its own file, so changing the degradation only recomputes that variant.
    """
    import cv2

    from app.ai.recognizers.face_engine import get_face_engine

    n = len(paths)
    rng = np.random.default_rng(seed + 1)
    scales = rng.uniform(0.12, 0.7, n).astype(np.float32)  # face short side ~ 12..70 px
    sigmas = rng.uniform(0.0, 2.5, n).astype(np.float32)
    jpeg_q = rng.integers(25, 71, n)
    out: dict[str, np.ndarray] = {}
    for v in VARIANTS:
        cache_file = cache_dir / f"face_eval_{v}_{n}_{seed}_{FEATURE_VERSION}.npz"
        if cache_file.exists():
            with np.load(cache_file, allow_pickle=False) as z:
                out.update({f"{v}_{k}": z[k] for k in z.files})
            continue
        engine = get_face_engine()
        engine.warmup()
        feats = {"ok": np.zeros(n, bool), "emb": np.zeros((n, 512), np.float32)}
        for f in ("size", "sharp", "yaw", "det"):
            feats[f] = np.zeros(n, np.float32)

        def work(i: int, v=v, engine=engine, feats=feats) -> None:
            img = cv2.imread(str(paths[i]))
            if img is None:
                return
            im = img if v == "clean" else degrade(img, float(scales[i]), float(sigmas[i]), int(jpeg_q[i]))
            r = analyse(engine, im)
            if r is None:
                return
            feats["ok"][i] = True
            feats["emb"][i] = r["emb"]
            for f in ("size", "sharp", "yaw", "det"):
                feats[f][i] = r[f]

        t0 = time.time()
        with ThreadPoolExecutor(workers) as pool:
            for done, _ in enumerate(pool.map(work, range(n)), 1):
                if done % 500 == 0:
                    rate = done / (time.time() - t0)
                    print(f"  [{v}] extracted {done}/{n} images ({rate:.1f}/s, eta {(n - done) / rate / 60:.1f} min)",
                          flush=True)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(cache_file, **feats)
        out.update({f"{v}_{k}": a for k, a in feats.items()})
    return out


# ======================================================================
# Scoring
# ======================================================================
def person_scores(strategy: str, gallery: list[np.ndarray], queries: np.ndarray) -> np.ndarray:
    """``(n_queries, n_people)`` score of each query against each person for a gallery strategy.

    max   - best cosine over the person's embeddings (what ``FaceGallery`` does today);
    mean  - cosine to the normalized mean embedding (one centroid per person);
    top2  - mean of the 2 best cosines of the person (all of them when the person has just one).
    """
    out = np.empty((len(queries), len(gallery)), np.float32)
    for p, emb in enumerate(gallery):
        if strategy == "max":
            out[:, p] = (queries @ emb.T).max(axis=1)
        elif strategy == "mean":
            c = emb.mean(axis=0)
            out[:, p] = queries @ (c / np.linalg.norm(c))
        elif strategy == "top2":
            s = np.sort(queries @ emb.T, axis=1)
            out[:, p] = s[:, -min(2, emb.shape[0]):].mean(axis=1)
        else:
            raise ValueError(strategy)
    return out


def make_trials(labels: np.ndarray, clean_ok: np.ndarray, *, trials: int, enrolled: int, gallery_k: int,
                max_genuine: int, max_impostor: int, seed: int) -> list[dict]:
    """Trial structure shared by every strategy / variant: who is enrolled, with which photos, which probes."""
    rng = np.random.default_rng(seed)
    n_people = int(labels.max()) + 1
    by_person = [np.flatnonzero(labels == p) for p in range(n_people)]
    eligible = [p for p in range(n_people) if int(clean_ok[by_person[p]].sum()) >= gallery_k + 1]
    out = []
    for _ in range(trials):
        people = rng.choice(eligible, size=min(enrolled, len(eligible)), replace=False)
        gal_idx, gen_idx, gen_person = [], [], []
        for slot, p in enumerate(people):
            usable = by_person[p][clean_ok[by_person[p]]]
            g = rng.choice(usable, size=gallery_k, replace=False)
            gal_idx.append(g)
            rest = np.setdiff1d(by_person[p], g)
            if len(rest) > max_genuine:
                rest = rng.choice(rest, size=max_genuine, replace=False)
            gen_idx.extend(rest.tolist())
            gen_person.extend([slot] * len(rest))
        imp_pool = np.flatnonzero(~np.isin(labels, people))
        imp_idx = rng.choice(imp_pool, size=min(max_impostor, len(imp_pool)), replace=False)
        out.append({
            "gal": gal_idx,
            "gen": np.asarray(gen_idx), "gen_person": np.asarray(gen_person),
            "imp": imp_idx, "imp_label": labels[imp_idx], "people": people,
        })
    return out


def evaluate(feats: dict, trials: list[dict], labels: np.ndarray, strategy: str, variant: str,
             keep: np.ndarray | None = None) -> dict:
    """Pooled scores of one (strategy, variant, quality mask). ``keep`` filters probes (not the gallery)."""
    ok = feats[f"{variant}_ok"] if keep is None else feats[f"{variant}_ok"] & keep
    probe_emb = feats[f"{variant}_emb"]
    gal_emb = feats["clean_emb"]
    gen_best, gen_right, imp_best = [], [], []
    per_trial = []
    n_gen_all = n_imp_all = n_gen_kept = n_imp_kept = 0
    for t in trials:
        gallery = [gal_emb[g] for g in t["gal"]]
        gm = ok[t["gen"]]
        im = ok[t["imp"]]
        n_gen_all += len(t["gen"])
        n_imp_all += len(t["imp"])
        n_gen_kept += int(gm.sum())
        n_imp_kept += int(im.sum())
        gs = person_scores(strategy, gallery, probe_emb[t["gen"][gm]])
        i_s = person_scores(strategy, gallery, probe_emb[t["imp"][im]])
        gb = gs.max(axis=1)
        right = gs.argmax(axis=1) == t["gen_person"][gm]
        ib = i_s.max(axis=1)
        gen_best.append(gb)
        gen_right.append(right)
        imp_best.append(ib)
        per_trial.append((gb, right, ib))
    return {
        "gen_best": np.concatenate(gen_best), "gen_right": np.concatenate(gen_right),
        "imp_best": np.concatenate(imp_best), "per_trial": per_trial,
        "kept": {"genuine": n_gen_kept / max(1, n_gen_all), "impostor": n_imp_kept / max(1, n_imp_all)},
        "n_genuine": int(len(np.concatenate(gen_best))), "n_impostor": int(len(np.concatenate(imp_best))),
    }


def far_frr(res: dict, thresholds: np.ndarray = THRESHOLDS) -> tuple[np.ndarray, np.ndarray]:
    gb, right, ib = res["gen_best"], res["gen_right"], res["imp_best"]
    far = (ib[None, :] >= thresholds[:, None]).mean(axis=1)
    tar = ((gb[None, :] >= thresholds[:, None]) & right[None, :]).mean(axis=1)
    return far, 1.0 - tar


def threshold_for_far(res: dict, target: float) -> float:
    far, _ = far_frr(res)
    idx = np.flatnonzero(far <= target)
    return float(THRESHOLDS[idx[0]]) if len(idx) else float(THRESHOLDS[-1])


def at_threshold(res: dict, t: float) -> dict:
    far, frr = far_frr(res, np.asarray([t]))
    tr_far = [float((ib >= t).mean()) for _, _, ib in res["per_trial"] if len(ib)]
    tr_frr = [float(1 - ((gb >= t) & r).mean()) for gb, r, _ in res["per_trial"] if len(gb)]
    return {
        "threshold": t, "FAR": float(far[0]), "FRR": float(frr[0]),
        "FAR_trial_std": float(np.std(tr_far)), "FRR_trial_std": float(np.std(tr_frr)),
        "rank1": float(res["gen_right"].mean()),
    }


# ======================================================================
# 2-of-3 voting at track level
# ======================================================================
def vote_tracks(feats: dict, trials: list[dict], labels: np.ndarray, strategy: str, variant: str,
                keep: np.ndarray | None, seed: int) -> dict:
    """3 distinct probes of one person per track; ``IdentityPolicy.confirmed_identity`` decides."""
    rng = np.random.default_rng(seed + 7)
    ok = feats[f"{variant}_ok"] if keep is None else feats[f"{variant}_ok"] & keep
    emb = feats[f"{variant}_emb"]
    gen_tracks, imp_tracks = [], []  # (3 best scores, 3 argmax, true slot or -1)
    for t in trials:
        gallery = [feats["clean_emb"][g] for g in t["gal"]]
        for slot in range(len(gallery)):
            idx = t["gen"][(t["gen_person"] == slot) & ok[t["gen"]]]
            if len(idx) >= 3:
                s = person_scores(strategy, gallery, emb[rng.choice(idx, 3, replace=False)])
                gen_tracks.append((s.max(1), s.argmax(1), slot))
        imp_ok = t["imp"][ok[t["imp"]]]
        lab = labels[imp_ok]
        for p in np.unique(lab)[: 200]:
            idx = imp_ok[lab == p]
            if len(idx) >= 3:
                s = person_scores(strategy, gallery, emb[rng.choice(idx, 3, replace=False)])
                imp_tracks.append((s.max(1), s.argmax(1), -1))

    def confirmed(best, arg, thr):
        names = [int(a) if b >= thr else -1 for b, a in zip(best, arg)]
        for n in set(names) - {-1}:
            if names.count(n) >= 2:
                return n
        return -1

    far, frr = [], []
    for thr in THRESHOLDS:
        far.append(np.mean([confirmed(b, a, thr) != -1 for b, a, _ in imp_tracks]) if imp_tracks else np.nan)
        frr.append(np.mean([confirmed(b, a, thr) != slot for b, a, slot in gen_tracks]) if gen_tracks else np.nan)
    return {"far": np.asarray(far), "frr": np.asarray(frr), "n_genuine": len(gen_tracks), "n_impostor": len(imp_tracks)}


# ======================================================================
# Plots (curves and histograms only: no images of faces ever leave the cache)
# ======================================================================
PALETTE = {"max": "#0072B2", "mean": "#D55E00", "top2": "#009E73"}  # Okabe-Ito, colour-blind safe
LABEL = {"max": "max of embeddings", "mean": "mean embedding", "top2": "top-2 mean"}


def plot_roc(results: dict, chosen: dict, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True)
    for ax, variant in zip(axes, VARIANTS):
        for s in STRATEGIES:
            far, frr = far_frr(results[(s, variant, "none")])
            order = np.argsort(far)
            ax.plot(np.maximum(far[order], 1e-5), 1 - frr[order], color=PALETTE[s], lw=1.8, label=LABEL[s])
        ax.axvline(0.01, color="#555", ls="--", lw=1)
        ax.text(0.0105, 0.04, "FAR = 1 %", fontsize=8, color="#555")
        ax.set_xscale("log")
        ax.set_xlim(1e-4, 1)
        ax.set_ylim(0, 1.0)
        ax.set_xlabel("FAR (false accepts of people not enrolled)")
        ax.set_title(f"{variant} probes")
        ax.grid(alpha=0.3)
    axes[0].set_ylabel("TAR = 1 - FRR (correct identification)")
    axes[1].legend(loc="lower right", fontsize=9)
    fig.suptitle("Open-set identification ROC, LFW, 30 enrolled people x 3 photos")
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


def plot_hist(results: dict, strategy: str, thresholds: dict, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True)
    bins = np.linspace(-0.1, 1.0, 56)
    for ax, variant in zip(axes, VARIANTS):
        r = results[(strategy, variant, "none")]
        ax.hist(r["imp_best"], bins=bins, density=True, alpha=0.6, color="#D55E00", label="impostor (not enrolled)")
        ax.hist(r["gen_best"], bins=bins, density=True, alpha=0.6, color="#0072B2", label="genuine (enrolled)")
        top = ax.get_ylim()[1]
        for (t, text, style) in ((thresholds[0.01], "FAR 1 %", "--"), (thresholds[0.001], "FAR 0.1 %", "-"),
                                 (0.5, "old default", ":")):
            ax.axvline(t, color="k", ls=style, lw=1.2)
            left = style == "--"  # the 1 % label goes left of its line so it does not run into the 0.1 % line
            ax.text(t - 0.008 if left else t + 0.008, top * (0.93 if style == "-" else 0.8 if left else 0.67),
                    f"{text}: {t:.2f}", fontsize=8, ha="right" if left else "left")
        ax.set_xlabel(f"best cosine score ({strategy} strategy)")
        ax.set_title(f"{variant} probes")
        ax.grid(alpha=0.3)
    axes[0].set_ylabel("density")
    axes[1].legend(fontsize=9, loc="center right")
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


def plot_quality(sweeps: dict, strategy: str, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 3, figsize=(13, 3.9))
    titles = {"size": "min face size (px)", "sharp": "min sharpness (Laplacian var.)", "yaw": "max yaw ratio"}
    for ax, key in zip(axes, ("size", "sharp", "yaw")):
        rows = [r for r in sweeps[key] if not (key == "yaw" and r["value"] > 2)]  # drop the "off" point
        xs = [r["value"] for r in rows]
        ax.plot(xs, [r["tar_at_far"] for r in rows], color="#0072B2", marker="o", ms=4)
        ax.plot(xs, [r["tar_at_far_0.1pct"] for r in rows], color="#009E73", marker="^", ms=4)
        ax.set_xlabel(titles[key])
        ax.set_ylim(0, 1)
        ax.grid(alpha=0.3)
        ax2 = ax.twinx()
        ax2.plot(xs, [r["rejected"] for r in rows], color="#D55E00", marker="s", ms=4, ls="--",
                 label="probes rejected")
        ax2.set_ylim(0, 1)
        if key == "sharp":
            ax.set_xscale("symlog", linthresh=10)
            ax.set_xlim(0, 900)
        if key == "yaw":
            ax.invert_xaxis()
    axes[0].set_ylabel("TAR at FAR 1 % (blue), 0.1 % (green)")
    axes[2].twinx().set_ylabel("rejected share of probes (orange)")
    fig.suptitle(f"Effect of each quality filter on degraded probes ({strategy} strategy)")
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


# ======================================================================
# Main experiment
# ======================================================================
def tar_at_far(res: dict, far_target: float) -> tuple[float, float]:
    t = threshold_for_far(res, far_target)
    a = at_threshold(res, t)
    return 1 - a["FRR"], t


def run_lfw(args) -> dict:
    cache_dir = Path(args.cache_dir).expanduser()
    paths, labels, names = lfw_index(cache_dir)
    if args.max_images:
        rng = np.random.default_rng(args.seed)
        sel = np.sort(rng.choice(len(paths), size=min(args.max_images, len(paths)), replace=False))
        paths = [paths[i] for i in sel]
        labels = labels[sel]
        _, labels = np.unique(labels, return_inverse=True)
    print(f"LFW: {len(paths)} images of {int(labels.max()) + 1} people with >= 2 photos")
    feats = extract(paths, cache_dir, args.seed, args.workers)

    summary: dict = {"dataset": {"name": "LFW funneled, people with >= 2 photos", "images": len(paths),
                                 "people": int(labels.max()) + 1},
                     "protocol": {"trials": args.trials, "enrolled": args.enrolled, "gallery_k": args.gallery_k,
                                  "seed": args.seed}}
    for v in VARIANTS:
        summary["dataset"][f"detected_{v}"] = float(feats[f"{v}_ok"].mean())
    trials = make_trials(labels, feats["clean_ok"], trials=args.trials, enrolled=args.enrolled,
                         gallery_k=args.gallery_k, max_genuine=5, max_impostor=args.max_impostor, seed=args.seed)

    results: dict = {}
    chosen: dict = {}
    summary["strategies"] = {}
    for variant in VARIANTS:
        for s in STRATEGIES:
            r = evaluate(feats, trials, labels, s, variant)
            results[(s, variant, "none")] = r
            t = threshold_for_far(r, args.far_target)
            chosen[(s, variant)] = t
            row = at_threshold(r, t)
            row["threshold_far_0.1pct"] = threshold_for_far(r, 0.001)
            row["at_0.5"] = at_threshold(r, 0.5)
            row["tar_at_far_0.1pct"] = 1 - at_threshold(r, row["threshold_far_0.1pct"])["FRR"]
            row["n_genuine"], row["n_impostor"] = r["n_genuine"], r["n_impostor"]
            summary["strategies"][f"{s}/{variant}"] = row
            print(f"[{variant:8s}] {s:5s} t@FAR<=1% = {t:.3f}  FRR = {row['FRR']:.3f}  "
                  f"(FAR {row['FAR']:.4f}, rank-1 {row['rank1']:.3f}) | at 0.5: FAR {row['at_0.5']['FAR']:.4f} "
                  f"FRR {row['at_0.5']['FRR']:.3f}")

    # ---- quality filter (degraded probes, --strategy)
    strat = args.strategy

    def deg(key):
        return feats[f"degraded_{key}"]

    none = results[(strat, "degraded", "none")]
    base_tar, base_t = tar_at_far(none, args.far_target)
    base_strict, _ = tar_at_far(none, 0.001)
    sweeps: dict = {"size": [], "sharp": [], "yaw": []}
    grids = {"size": [0, 16, 24, 32, 40, 48, 64, 80], "sharp": [0, 20, 50, 100, 200, 400, 800],
             "yaw": [9.0, 1.0, 0.8, 0.6, 0.5, 0.4, 0.3, 0.2]}
    masks = {"size": lambda v: deg("size") >= v, "sharp": lambda v: deg("sharp") >= v, "yaw": lambda v: deg("yaw") <= v}

    def rejected(r):
        """Share of probes (mean of genuine and impostor) the quality filter removed."""
        return max(0.0, 1 - float(np.mean([r["kept"]["genuine"] / max(1e-9, none["kept"]["genuine"]),
                                           r["kept"]["impostor"] / max(1e-9, none["kept"]["impostor"])])))

    for key, grid in grids.items():
        for v in grid:
            r = evaluate(feats, trials, labels, strat, "degraded", masks[key](v))
            tar, t = tar_at_far(r, args.far_target)
            sweeps[key].append({"value": v, "tar_at_far": tar, "tar_at_far_0.1pct": tar_at_far(r, 0.001)[0],
                                "threshold": t, "rejected": rejected(r)})
    summary["quality_sweeps"] = sweeps
    summary["quality_baseline"] = {"tar_at_far": base_tar, "tar_at_far_0.1pct": base_strict, "threshold": base_t,
                                   "strategy": strat}

    # Combined filters. Operating points: the threshold for FAR <= 1 % and <= 0.1 % of the filtered probes.
    combos = {
        "no filter": (0, 0, 99.0),
        "size>=16 (previous default)": (16, 0, 99.0),
        f"size>={args.size:g} (chosen)": (args.size, 0, 99.0),
        f"size>={args.size:g}, yaw<=0.5": (args.size, 0, 0.5),
        f"size>={args.size:g}, sharp>=100, yaw<=0.5": (args.size, 100, 0.5),
    }
    summary["quality_combined"] = {}
    for lbl, (a, b, c) in combos.items():
        keep = (deg("size") >= a) & (deg("sharp") >= b) & (deg("yaw") <= c)
        r = evaluate(feats, trials, labels, strat, "degraded", keep)
        row = {"rejected_genuine": 1 - r["kept"]["genuine"] / max(1e-9, none["kept"]["genuine"]),
               "rejected_impostor": 1 - r["kept"]["impostor"] / max(1e-9, none["kept"]["impostor"])}
        for tag, target in (("far_1pct", 0.01), ("far_0.1pct", 0.001)):
            t = threshold_for_far(r, target)
            at = at_threshold(r, t)
            row[tag] = {"threshold": t, "FAR": at["FAR"], "FRR": at["FRR"]}
        results[(strat, "degraded", lbl)] = r
        summary["quality_combined"][lbl] = row
        print(f"[quality] {lbl}: 1%: t={row['far_1pct']['threshold']:.3f} FRR={row['far_1pct']['FRR']:.3f} | "
              f"0.1%: t={row['far_0.1pct']['threshold']:.3f} FRR={row['far_0.1pct']['FRR']:.3f} | "
              f"rejected {row['rejected_genuine']:.1%}/{row['rejected_impostor']:.1%}")

    # ---- recommended operating point (chosen filter, FAR target of --far-target applied to BOTH variants)
    chosen_keep = deg("size") >= args.size
    rec_t = {}
    for target in (0.01, 0.001):
        t_clean = threshold_for_far(results[(strat, "clean", "none")], target)
        t_deg = threshold_for_far(results[(strat, "degraded", f"size>={args.size:g} (chosen)")], target)
        rec_t[target] = max(t_clean, t_deg)
    summary["recommended"] = {"strategy": strat, "min_face_px": args.size}
    for target, t in rec_t.items():
        tag = f"far_{target * 100:g}pct"
        summary["recommended"][tag] = {
            "threshold": t,
            "clean": at_threshold(results[(strat, "clean", "none")], t),
            "degraded_filtered": at_threshold(results[(strat, "degraded", f"size>={args.size:g} (chosen)")], t),
            "degraded_unfiltered": at_threshold(results[(strat, "degraded", "none")], t),
        }
        print(f"[recommended {tag}] t={t:.3f} " + " ".join(
            f"{k}: FAR {v['FAR']:.4f} FRR {v['FRR']:.3f}" for k, v in summary["recommended"][tag].items()
            if isinstance(v, dict)))

    # ---- voting at track level (2 of 3, IdentityPolicy)
    summary["voting"] = {}
    for variant, keep in (("clean", None), ("degraded", None), ("degraded", chosen_keep)):
        tr = vote_tracks(feats, trials, labels, strat, variant, keep, args.seed)
        label = variant + ("+size filter" if keep is not None else "")
        entry = {"tracks_genuine": tr["n_genuine"], "tracks_impostor": tr["n_impostor"]}
        for tag, t in (("t_far_1pct", rec_t[0.01]), ("t_far_0.1pct", rec_t[0.001]), ("t_0.5", 0.5)):
            i = int(np.argmin(np.abs(THRESHOLDS - t)))
            entry[tag] = {"threshold": t, "track_FAR": float(tr["far"][i]), "track_FRR": float(tr["frr"][i])}
        summary["voting"][label] = entry
        print(f"[voting {label}] {entry}")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not args.skip_plots:
        plot_roc(results, chosen, out_dir / "face_roc.png")
        plot_hist(results, strat, rec_t, out_dir / "face_score_hist.png")
        plot_quality(sweeps, strat, out_dir / "face_quality.png")
        print(f"plots written to {out_dir}")
    summary["feature_distribution"] = {
        v: {k: [float(x) for x in np.percentile(feats[f"{v}_{k}"][feats[f"{v}_ok"]], [5, 25, 50, 75, 95])]
            for k in ("size", "sharp", "yaw", "det")} for v in VARIANTS}
    return summary


# ======================================================================
# Local sanity check (aggregate numbers only: never names, never images)
# ======================================================================
def run_local(args, lfw_summary_threshold: float) -> dict:
    """Leave-one-out on the people found under ``--local-dir`` (``<root>/**/<person>/*.jpg``).

    Prints aggregate statistics only. The directory holds real people's photos: nothing from it is cached,
    plotted or written to the JSON except these aggregates.
    """
    import cv2

    from app.ai.recognizers.face_engine import get_face_engine

    engine = get_face_engine()
    people: dict[Path, list[np.ndarray]] = {}
    for img_path in sorted(Path(args.local_dir).rglob("*")):
        if img_path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".jfif", ".bmp"}:
            continue
        img = cv2.imread(str(img_path))
        face = engine.detect_largest(img) if img is not None else None
        if face is not None:
            people.setdefault(img_path.parent, []).append(engine.embed(img, face.landmarks))
    people = {k: v for k, v in people.items() if len(v) >= 2}
    gen = []
    for p, embs in people.items():
        for i, q in enumerate(embs):
            others = [e for j, e in enumerate(embs) if j != i]
            gen.append(float((np.stack(others) @ q).max()))
    out = {"people": len(people), "photos": sum(len(v) for v in people.values()), "genuine_probes": len(gen)}
    if gen:
        out["genuine_score_min"] = round(min(gen), 3)
        out["genuine_score_median"] = round(float(np.median(gen)), 3)
        out["leave_one_out_FRR_at_t"] = round(float(np.mean(np.asarray(gen) < lfw_summary_threshold)), 3)
    # Cross-person scores between the local people (they are different people: all are impostor pairs).
    keys = list(people)
    cross = [float((np.stack(people[a]) @ q).max()) for a in keys for b in keys if a != b for q in people[b]]
    if cross:
        out["cross_person_score_max"] = round(max(cross), 3)
    if args.local_video:
        cap = cv2.VideoCapture(str(args.local_video))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        step = max(1, int(fps))  # one frame per second
        gallery = np.stack([e for v in people.values() for e in v]) if people else None
        n = found = hits = 0
        frame_i = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame_i % step == 0:
                n += 1
                face = engine.detect_largest(frame)
                if face is not None and gallery is not None:
                    found += 1
                    hits += int(float((gallery @ engine.embed(frame, face.landmarks)).max()) >= lfw_summary_threshold)
            frame_i += 1
        out["video_frames_sampled"], out["video_faces_found"], out["video_frames_matched_at_t"] = n, found, hits
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache-dir", default="~/.cache/camera-ai-face-eval", help="LFW download + feature cache (outside git)")
    ap.add_argument("--out-dir", default=str(REPO / "docs" / "img"))
    ap.add_argument("--results-json", default=None, help="write every number here")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--trials", type=int, default=100)
    ap.add_argument("--enrolled", type=int, default=30, help="people in the gallery per trial")
    ap.add_argument("--gallery-k", type=int, default=3, help="photos per enrolled person")
    ap.add_argument("--max-impostor", type=int, default=2000, help="impostor probes per trial")
    ap.add_argument("--far-target", type=float, default=0.01)
    ap.add_argument("--workers", type=int, default=4, help="extraction threads")
    ap.add_argument("--max-images", type=int, default=0, help="subsample LFW (smoke test)")
    ap.add_argument("--skip-plots", action="store_true")
    ap.add_argument("--size", type=float, default=32, help="min face size (px) of the recommended quality filter")
    ap.add_argument("--strategy", choices=STRATEGIES, default="mean", help="gallery strategy for quality/voting")
    ap.add_argument("--local-dir", default=None, help="folder of <person>/<photos>: aggregate sanity check only")
    ap.add_argument("--local-video", default=None, help="video whose frames (1/s) are matched against --local-dir")
    args = ap.parse_args()

    summary = run_lfw(args)
    if args.local_dir:
        t = summary["recommended"]["far_0.1pct"]["threshold"]
        summary["local_sanity"] = run_local(args, t)
        print("[local sanity, aggregate only]", summary["local_sanity"])
    if args.results_json:
        Path(args.results_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.results_json).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"results written to {args.results_json}")


if __name__ == "__main__":
    main()
