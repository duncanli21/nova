# Modified by the Nova project; see nova_core/CHANGES.md.
"""ask_frontier: a tool from the training data (catalog declaration used verbatim), backed by
GLM-5.3 Flash on Fireworks. Same async shape as in training: {task_id} at once ("f1", "f2", ...),
later {answer, confidence, task_id} (or {error, task_id}) inserted into the conversation;
task_status / cancel_task cover these tasks too. The model sees the recent conversation, as the
catalog promises ("a larger frontier model with the full conversation context").

Paid: Fireworks serverless, key from FIREWORKS_API_KEY (never logged). Prices checked 2026-09-26:
$0.15 / M input, $0.50 / M output; every task's tokens (and, for that model only, its cost) go to
frontier_tasks.jsonl in the plugin's data folder."""

from __future__ import annotations

import asyncio
import json
import re
import time

import aiohttp
from speakrail.plugin_api.prompts import SYS
from speakrail.plugin_api.runs import write_record
from speakrail.plugin_api.wordings import (
    FAILED,
    REFUSED,
    TIMEOUT,
    UNAVAILABLE,
    UNREADABLE,
    failed,
)

ENDPOINT = "https://api.fireworks.ai/inference/v1/chat/completions"
MODEL = "accounts/fireworks/models/glm-5p3-flash"
PRICE_IN, PRICE_OUT = 0.15, 0.50  # $ per million tokens (2026-09-26)
EFFORT = {"quick": "low", "standard": "medium", "deep": "high"}
MAX_TOKENS = {"quick": 4000, "standard": 8000, "deep": 16000}
TIMEOUT_S = {"quick": 90, "standard": 240, "deep": 600}
BUSY = (429, 500, 502, 503, 504)  # statuses worth another post after a pause
# Nova: what stands in the log record where a service echoed the key back
KEY_SHOWN = "<FIREWORKS_API_KEY>"
# Nova: what stands in the answer the model is given where the service echoed the key back
KEY_REMOVED = "[key removed]"
# Nova: enough of a service's error text to tell what went wrong, from the record
DETAIL_CUT = 200


class _NoKey(Exception):
    """Nova: the key was removed after load: a post without one could only be refused"""


class FrontierTasks:
    """Nova: the hosted ask_frontier provider; core's task registry runs each question, and
    ask(job) is one question"""

    # Nova: the longest a question takes by itself: three posts at the deepest depth's limit and
    # the pauses of 3 s and 6 s between them (run's loop); the registry stops it a margin after
    # this
    limit_s = 3 * TIMEOUT_S["deep"] + 3 + 6

    def __init__(self, key, log_dir=None, model=MODEL):
        self.log_dir, self.model = log_dir, model
        self.key = key  # Nova: a function giving the secret now, read for each post

    async def ask(self, job):
        job.show(self.model)
        tid, depth, t0 = job.task_id, job.depth, time.monotonic()
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYS},
                {"role": "user", "content": job.prompt},
            ],
            "max_tokens": MAX_TOKENS[depth],
            "temperature": 0.6,
            "top_p": 0.95,
            "reasoning_effort": EFFORT[depth],
        }
        rec = {
            "task_id": tid,
            "asked_in": job.session_id,  # Nova: the log is the plugin's now, not the session's
            # Nova: a private asker's words stay theirs: the log keeps only how long they were
            **(
                {"question_chars": len(job.question)}
                if job.asker_private
                else {"question": job.question}
            ),
            "depth": depth,
            "model": self.model,
            "t_start": time.time(),
        }
        wording = FAILED  # Nova: what an exception from here on means
        # Nova: every key a post of this question carried, each kept out of the record: the
        # secret may hold another key, or none, by the time the record is written
        posted = []
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_S[depth])
            ) as http:
                for attempt in range(3):
                    # Nova: read once per post, and no post without it: the key may go
                    # during a back-off, and an empty bearer could only be refused
                    key = self.key()
                    if not key:
                        raise _NoKey
                    posted.append(key)
                    async with http.post(
                        ENDPOINT, json=body, headers={"Authorization": f"Bearer {key}"}
                    ) as r:
                        txt = await r.text()
                        if r.status == 200:
                            break
                        if (
                            r.status == 400
                            and "reasoning" in txt.lower()
                            and "reasoning_effort" in body
                        ):
                            body.pop("reasoning_effort")
                            continue  # a model without the knob
                        if r.status not in BUSY or attempt == 2:
                            wording = UNAVAILABLE if r.status in BUSY else REFUSED
                            raise RuntimeError(f"fireworks {r.status}: {_cut(txt, posted)}")
                    await asyncio.sleep(3 * (attempt + 1))
                else:  # Nova: the reasoning retry had no post left
                    wording = REFUSED
                    raise RuntimeError(f"fireworks {r.status}: {_cut(txt, posted)}")
            wording = UNREADABLE
            d = json.loads(txt)
            msg = d["choices"][0]["message"]
            u = d.get("usage") or {}
            # Nova: a key the service echoed never reaches the model (nor, through its answer,
            # the timeline, the page or a later hand-off), whatever is cut from the text later
            text = _hidden((msg.get("content") or "").strip(), posted, KEY_REMOVED)
            m = re.search(r"\n?\s*confidence:\s*(high|medium|low)\W*$", text, re.I)
            conf = m.group(1).lower() if m else None
            if m:
                text = text[: m.start()].strip()
            finish = d["choices"][0].get("finish_reason")
            spent = (u.get("prompt_tokens") or 0) * PRICE_IN + (
                u.get("completion_tokens") or 0
            ) * PRICE_OUT
            # Nova: the prices are MODEL's: another model's cost is not known here
            cost = {"usd": round(spent / 1e6, 5)} if self.model == MODEL else {}
            rec.update(
                prompt_tokens=u.get("prompt_tokens"),
                completion_tokens=u.get("completion_tokens"),
                **cost,
                finish=finish,
            )
            result = (
                {
                    "task_id": tid,
                    "answer": text,  # Nova: core's registry cuts it
                    **({"confidence": conf} if conf else {}),
                }
                if text
                else failed(rec, tid, UNREADABLE, f"no answer ({finish})")
            )
        except asyncio.CancelledError:
            rec.update(cancelled=True)
            self._log(_hidden(rec, posted))
            raise
        except _NoKey:
            result = failed(rec, tid, UNAVAILABLE, "no key")
        except TimeoutError:
            result = failed(rec, tid, TIMEOUT, "timeout")
        except (
            aiohttp.ClientError,
            OSError,
        ) as e:  # Nova: no program is started here: the network's
            result = failed(rec, tid, UNAVAILABLE, f"{type(e).__name__}: {_cut(str(e), posted)}")
        except Exception as e:  # the conversation goes on
            result = failed(rec, tid, wording, f"{type(e).__name__}: {_cut(str(e), posted)}")
        rec.update(result=result, elapsed_s=round(time.monotonic() - t0, 1))
        self._log(_hidden(rec, posted))
        return {
            k: v for k, v in result.items() if k != "task_id"
        }  # Nova: the registry puts task_id first

    def _log(self, rec):
        write_record(self.log_dir, "frontier_tasks.jsonl", rec)


def _cut(text: str, keys: list[str], limit: int = DETAIL_CUT) -> str:
    """Nova: the start of a service's text, the keys replaced first: a cut through a key would
    leave its first characters where the replace no longer finds it"""
    return _hidden(text, keys)[:limit]


def _hidden(value, keys, shown=KEY_SHOWN):
    """Nova: `value` with each of the keys replaced by `shown` in every text in it, names
    included: the service fills some of the record (finish, the answer) with whatever it sends"""
    if isinstance(value, str):
        # the longest first, so that a key inside another leaves none of the other behind
        for key in sorted(set(keys), key=len, reverse=True):
            value = value.replace(key, shown)
        return value
    if isinstance(value, dict):
        return {_hidden(k, keys, shown): _hidden(v, keys, shown) for k, v in value.items()}
    if isinstance(value, list):
        return [_hidden(v, keys, shown) for v in value]
    return value
