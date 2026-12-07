"""Popularity: where a model stands on the Artificial Analysis leaderboards
(``popularity.json``, built by ``mcp/scripts/refresh_popularity.py``).

Only data: the service never reorders a list by it; the GUI sorts by the
``rank`` each model row carries. A model row gets

* ``popularity`` — ``{board: rank}`` for every board of its modality it is on;
* ``rank`` — its best rank there (the sort key);
* ``rank_badge`` — ``{board, label, rank, score}`` of its best rank whose id
  mapping is not a guess (a guessed mapping only orders the list).

A model on no board gets none of the three.

Ids are matched in a normalised form: case, a leading ``~``, a ``:batch``
style suffix and dots versus dashes do not matter (``claude-opus-5-5`` and
``anthropic/claude-opus-5.5:batch`` both find their rows).
"""

from __future__ import annotations

import copy
import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: board key -> the modality it ranks and its name on the page
BOARDS: dict[str, dict[str, str]] = {
    "text": {"modality": "text", "label": "智慧指數"},
    "image_t2i": {"modality": "image", "label": "文生圖"},
    "image_edit": {"modality": "image", "label": "改圖"},
    "video_t2v": {"modality": "video", "label": "文生影片"},
    "video_i2v": {"modality": "video", "label": "圖生影片"},
    "speech": {"modality": "speech", "label": "語音合成"},
    "music_vocals": {"modality": "music", "label": "音樂・人聲"},
    "music_instrumental": {"modality": "music", "label": "音樂・純音樂"},
}
CONFIDENCES = ("sure", "likely", "guess")
#: an id of a live roster (OpenRouter): vendor/name
ROSTER_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$")

AA_METRIC_KEYS = (
    "score",
    "cost_per_task",
    "time_per_task_min",
    "speed_tps",
    "ttfa_s",
    "omniscience",
    "coding_fc",
    "coding_tb",
    "pareto_cost",
    "pareto_time",
)
_AA_NUMERIC_KEYS = ("score", "cost_per_task", "time_per_task_min", "speed_tps", "ttfa_s", "omniscience", "coding_fc", "coding_tb")
_AA_NON_NEGATIVE_KEYS = ("cost_per_task", "time_per_task_min", "speed_tps", "ttfa_s")
_AA_BOOL_KEYS = ("open_weights", "pareto_cost", "pareto_time")
_AA_EXTENDED_KEYS = frozenset(AA_METRIC_KEYS) - {"score"}


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def compute_pareto_flags(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute ``pareto_cost`` (Intelligence vs. Cost/Task) and ``pareto_time``
    (Intelligence vs. Time/Task) in place on text leaderboard rows.

    A model lies on the cost Pareto frontier iff no other model has a strictly
    lower ``cost_per_task`` with ``score`` >= its score (or equal cost with
    strictly higher score). Missing cost/time yields ``False``.
    """
    for r in rows:
        score = r.get("score")
        cost = r.get("cost_per_task")
        if _is_num(score) and _is_num(cost):
            r["pareto_cost"] = not any(
                o is not r
                and _is_num(o.get("score"))
                and _is_num(o.get("cost_per_task"))
                and o["cost_per_task"] <= cost
                and o["score"] >= score
                and (o["cost_per_task"] < cost or o["score"] > score)
                for o in rows
            )
        elif "cost_per_task" in r:
            r["pareto_cost"] = False

        t = r.get("time_per_task_min")
        if _is_num(score) and _is_num(t):
            r["pareto_time"] = not any(
                o is not r
                and _is_num(o.get("score"))
                and _is_num(o.get("time_per_task_min"))
                and o["time_per_task_min"] <= t
                and o["score"] >= score
                and (o["time_per_task_min"] < t or o["score"] > score)
                for o in rows
            )
        elif "time_per_task_min" in r:
            r["pareto_time"] = False
    return rows


def _row_aa_metrics(row: dict[str, Any]) -> dict[str, Any] | None:
    if not any(k in row for k in _AA_EXTENDED_KEYS):
        return None
    return {k: row.get(k) for k in AA_METRIC_KEYS}


def norm_id(model_id: str) -> str:
    """The form two spellings of one model share."""
    s = model_id.strip().lower().lstrip("~")
    s = s.split(":", 1)[0]
    return s.replace(".", "-")


def validate(doc: dict[str, Any], curated: dict[str, set[str]] | None = None) -> list[str]:
    """Problems in a ``popularity.json`` document, one line each. ``curated``
    (modality -> curated ids, aliases included) checks that a direct id (no
    ``/``) is a model the catalog has; an OpenRouter id must at least have
    the roster's ``vendor/name`` shape (the roster is live)."""
    problems: list[str] = []
    boards = doc.get("boards")
    if not isinstance(boards, dict):
        return ["popularity.json: boards is missing"]
    for key, b in boards.items():
        where = f"popularity.boards.{key}"
        if key not in BOARDS:
            problems.append(f"{where}: unknown board (known: {', '.join(BOARDS)})")
            continue
        if b.get("modality") != BOARDS[key]["modality"]:
            problems.append(f"{where}: modality {b.get('modality')!r} is not {BOARDS[key]['modality']!r}")
        last = 0
        for r in b.get("rows") or []:
            rank = r.get("rank")
            if not isinstance(rank, int) or rank <= last:
                problems.append(f"{where}: rank {rank!r} is not a whole number above {last}")
            else:
                last = rank
            for mk in _AA_NUMERIC_KEYS:
                if mk in r and r[mk] is not None:
                    if not _is_num(r[mk]):
                        problems.append(f"{where} #{rank}: {mk} {r[mk]!r} is not numeric")
                    elif mk in _AA_NON_NEGATIVE_KEYS and r[mk] < 0:
                        problems.append(f"{where} #{rank}: {mk} {r[mk]!r} must be >= 0")
            for bk in _AA_BOOL_KEYS:
                if bk in r and r[bk] is not None and not isinstance(r[bk], bool):
                    problems.append(f"{where} #{rank}: {bk} {r[bk]!r} must be boolean")
            if "effort_curve" in r and r["effort_curve"] is not None:
                ec = r["effort_curve"]
                if not isinstance(ec, list) or any(not isinstance(pt, dict) or not pt.get("effort") for pt in ec):
                    problems.append(f"{where} #{rank}: effort_curve must be a list of objects with effort")
            for i in r.get("ids") or []:
                mid, conf = i.get("id"), i.get("confidence")
                if conf not in CONFIDENCES:
                    problems.append(f"{where} #{rank}: {mid!r} has confidence {conf!r} (known: {', '.join(CONFIDENCES)})")
                if not isinstance(mid, str) or not mid or mid != mid.strip():
                    problems.append(f"{where} #{rank}: bad id {mid!r}")
                elif "/" in mid:
                    if not ROSTER_ID.match(mid):
                        problems.append(f"{where} #{rank}: {mid!r} is not a vendor/name roster id")
                elif curated is not None and mid not in curated.get(BOARDS[key]["modality"], set()):
                    problems.append(f"{where} #{rank}: {mid!r} is not a curated {BOARDS[key]['modality']} model")
    return problems


class Popularity:
    """The leaderboard ranks, indexed by (modality, normalised id)."""

    def __init__(self, path: Path | None = None):
        self._custom_path = path is not None
        self.bundled_path = path or Path(__file__).with_name("popularity.json")
        self.path = self.bundled_path
        self.source: str = "bundled"
        self.doc: dict[str, Any] = {}
        self._index: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
        self.load()

    def load(self) -> None:
        target = self.bundled_path
        source = "bundled"
        if not self._custom_path:
            from .remote import select_popularity_path

            target, source = select_popularity_path(self.bundled_path)
        try:
            self.doc = json.loads(target.read_text(encoding="utf-8"))
            self.path = target
            self.source = source
        except (OSError, ValueError) as e:  # a missing or broken file costs the ordering, nothing else
            if target != self.bundled_path:
                try:
                    self.doc = json.loads(self.bundled_path.read_text(encoding="utf-8"))
                    self.path = self.bundled_path
                    self.source = "bundled"
                except (OSError, ValueError):
                    logger.error("popularity.json unreadable: %s", e)
                    self.doc = {}
            else:
                logger.error("popularity.json unreadable: %s", e)
                self.doc = {}
        self._index.clear()
        for key, b in (self.doc.get("boards") or {}).items():
            meta = BOARDS.get(key)
            if not meta:
                continue
            rows = b.get("rows") or []
            if key == "text" and any("cost_per_task" in r or "time_per_task_min" in r for r in rows) and not all(
                "pareto_cost" in r and "pareto_time" in r for r in rows if "cost_per_task" in r or "time_per_task_min" in r
            ):
                compute_pareto_flags(rows)
            for r in rows:
                aa = _row_aa_metrics(r)
                for i in r.get("ids") or []:
                    if not isinstance(i.get("id"), str):
                        continue
                    slot = self._index.setdefault((meta["modality"], norm_id(i["id"])), {})
                    cur = slot.get(key)
                    sure = i.get("confidence") != "guess"
                    if cur is None:
                        cur = slot[key] = {"rank": r["rank"], "badge": None, "aa_metrics": aa}
                    else:
                        if r["rank"] < cur["rank"]:
                            cur["rank"] = r["rank"]
                            if aa is not None:
                                cur["aa_metrics"] = aa
                        elif cur.get("aa_metrics") is None and aa is not None:
                            cur["aa_metrics"] = aa
                    if sure and (cur["badge"] is None or r["rank"] < cur["badge"]["rank"]):
                        cur["badge"] = {"board": key, "label": meta["label"], "rank": r["rank"], "score": r.get("score")}

    def boards(self) -> dict[str, dict[str, Any]]:
        """Each board's label, source and version (no rows)."""
        return {k: {kk: v for kk, v in b.items() if kk != "rows"} for k, b in (self.doc.get("boards") or {}).items()}

    def full_boards(self) -> dict[str, Any]:
        """Full leaderboard snapshot including all rows and multi-dimensional metrics."""
        return {
            "source": self.doc.get("source"),
            "fetched_at": self.doc.get("fetched_at"),
            "boards": copy.deepcopy(self.doc.get("boards") or {}),
        }

    def lookup(self, model_id: str, modality: str, aliases: list[str] | tuple[str, ...] = ()) -> dict[str, Any] | None:
        """``{popularity, rank, rank_badge?, aa_metrics?}`` for a model, or ``None`` when it is on no board."""
        ranks: dict[str, int] = {}
        badges: list[dict[str, Any]] = []
        best_aa: tuple[int, dict[str, Any]] | None = None
        for mid in (model_id, *aliases):
            for key, v in (self._index.get((modality, norm_id(mid))) or {}).items():
                ranks[key] = min(ranks.get(key, v["rank"]), v["rank"])
                if v["badge"]:
                    badges.append(v["badge"])
                if v.get("aa_metrics") and (best_aa is None or v["rank"] < best_aa[0]):
                    best_aa = (v["rank"], v["aa_metrics"])
        if not ranks:
            return None
        out: dict[str, Any] = {"popularity": ranks, "rank": min(ranks.values())}
        if badges:
            out["rank_badge"] = dict(min(badges, key=lambda b: b["rank"]))
        if best_aa is not None:
            out["aa_metrics"] = dict(best_aa[1])
        return out


#: process-wide; read once (the file ships with the package)
popularity = Popularity()
