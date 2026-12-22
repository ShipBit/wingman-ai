"""The decision model, reached through the provider the user picked.

A decision model does not write text. It takes a state and a set of typed
questions and answers all of them in one parallel pass — a `noul` is a yes/no
as a probability, a `choice` picks one of up to 255 named options, a `score`
rates on ordered levels. Every answer carries a calibrated confidence, which
is the whole point: we can act on the confident ones and let the rest fall
through to the model that would have decided anyway.

Because the questions are evaluated in parallel, asking five costs about the
same wall clock as asking one. So the callers here ask everything they might
want in a single call and throw away what the turn did not need, rather than
making one round trip per decision.

The request is TypeSafe's System One format, and every provider speaks it
unchanged, so a provider is no more than a URL, a key and a model name:

- Wingman Pro: the plan pays and the backend picks the model. Core sends no
  model, so it can be swapped in /admin without a Wingman release.
- OpenRouter: the user's own key, and any decision model OpenRouter lists —
  Jev, Clef, Perplexity's Decider and the rest answer the same request.
- A server of the user's: oMLX, local-jev, opendecider and others serve
  ``/v1/systemone`` too, most of them from a small local chat model.

Failures never raise. Every decision this model makes has an existing path
behind it — the main LLM, a word match, a token threshold — and a backend
that is down or slow must cost a few milliseconds, not the turn.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

from api.enums import DecisionModelProvider, LogType
from services.printr import Printr
from services.provider_errors import Outage

printr = Printr()

OPENROUTER_URL = "https://openrouter.ai/api/v1/systemone"
"""OpenRouter's System One route. Its other one, ``/api/alpha/decisions``,
takes the same body and answered identically on 2026-11-05."""

SERVER_SECRET = "decision_model_server"
"""The API key of a server of the user's, if it wants one (oMLX does)."""

STATE_CHARS = 120
"""The state can be a whole tool response. This is enough to see what was
being decided about."""

RUNNERS_UP = 2
"""Options listed after the chosen one, and only those with at least
``RUNNER_UP_MIN`` of the share. A wrong choice at 0.51 against 0.49 is a
different problem from a wrong one at 0.99 — the log has to show which."""

RUNNER_UP_MIN = 0.01

PRICE_PER_INPUT_TOKEN = 0.042 / 1_000_000
"""TypeSafe's list price, $0.042 per million input tokens, output free. A
53-command Choice measured 1,224 input tokens, so about $0.00005 a call."""

DEFAULT_TIMEOUT = 4.0
"""Jev answers in 70-500 ms direct, p50 503 ms through Wingman Pro, which adds
a hop. Two seconds looked generous against the first of those numbers and was
not: measured 2026-09-20, a normal call through Pro hit it and fell back for
nothing, paying the wait *and* losing the answer.

Four is the point where waiting has stopped being worth it — a chat model's
own p95 is 1.7 s and its worst measured call 7.5 s, so the fallback is not
cheap either. It only bites when something is actually wrong."""


def guidance(
    what: str,
    not_for: Optional[str] = None,
    examples: Optional[list[str]] = None,
) -> Any:
    """Instructions or an option description, plain or structured.

    A bare sentence is enough most of the time. When two things are easy to
    confuse, saying what something is *not* for separates them better than a
    longer description of what it is: measured on the same transcript, a
    structured instruction took the answer from 0.90 confidence to 1.00.

    Returns the plain string when there is nothing to add, so a caller can
    always route through here without producing noise in the request.
    """
    if not_for is None and not examples:
        return what
    block: dict[str, Any] = {"what": what}
    if not_for:
        block["not_for"] = not_for
    if examples:
        block["examples"] = list(examples)
    return block


def noul(
    instructions: str,
    not_for: Optional[str] = None,
    examples: Optional[list[str]] = None,
) -> dict:
    """A yes/no question. The answer is a probability, not a boolean."""
    return {"type": "noul", "instructions": guidance(instructions, not_for, examples)}


def choice(
    instructions: str,
    criteria: dict[str, Any],
    not_for: Optional[str] = None,
    examples: Optional[list[str]] = None,
) -> dict:
    """One of ``criteria``, which maps option name to a description.

    Up to 255 options. A description may be None, a sentence, or the
    structured form from ``guidance()``. Give one to every option that has a
    near neighbour: on Wingman's own command routing, descriptions cut wrong
    answers from 16 to 3 out of 152 and cost nothing in latency.
    """
    return {
        "type": "choice",
        "instructions": guidance(instructions, not_for, examples),
        "criteria": criteria,
    }


def score(
    instructions: str,
    criteria: list[str],
    not_for: Optional[str] = None,
    examples: Optional[list[str]] = None,
) -> dict:
    """A rating on the ordered levels in ``criteria``, lowest first.

    The answer is not one of the levels. It is a position on the scale they
    span — ``1.99`` on three levels means "almost entirely the third one" —
    plus a legend mapping index to label. ``DecisionResult.level()`` turns that
    back into the label a caller asked about.
    """
    return {
        "type": "score",
        "instructions": guidance(instructions, not_for, examples),
        "criteria": criteria,
    }


@dataclass
class DecisionResult:
    """What came back, plus what it cost us in time and money."""

    answers: dict[str, Any] = field(default_factory=dict)
    seconds: float = 0.0
    cost: float = 0.0
    """What the provider billed. OpenRouter reports it in ``usage.cost``;
    through Wingman Pro the gateway's figure came back as 0 on every call
    measured 2026-09-20, so use ``estimated_cost`` for anything that has to
    add up there. A server of the user's costs nothing."""
    input_tokens: int = 0
    model: str = ""
    """The model that answered, as the provider names it, e.g.
    ``typesafe/jev-1.14-20261014``. Empty when nothing came back."""
    error: Optional[str] = None

    @property
    def estimated_cost(self) -> float:
        """Input tokens at Jev's list price. Output is free."""
        return self.input_tokens * PRICE_PER_INPUT_TOKEN

    @property
    def ok(self) -> bool:
        return self.error is None

    def noul(self, key: str, threshold: float = 0.5) -> Optional[bool]:
        """The yes/no answer, or None if it was not asked or the call failed.

        ``threshold`` is where yes starts. Raise it for a decision that is
        expensive to get wrong in the yes direction.
        """
        answer = self.answers.get(key)
        if not answer:
            return None
        value = answer.get("noul")
        return None if value is None else value >= threshold

    def noul_value(self, key: str) -> Optional[float]:
        """The raw probability, for callers that set their own threshold."""
        answer = self.answers.get(key)
        return None if not answer else answer.get("noul")

    def choice(self, key: str, min_confidence: float = 0.0) -> Optional[str]:
        """The chosen option, or None below ``min_confidence``."""
        answer = self.answers.get(key)
        if not answer or answer.get("choice") is None:
            return None
        if float(answer.get("confidence") or 0.0) < min_confidence:
            return None
        return answer["choice"]

    def confidence(self, key: str) -> float:
        answer = self.answers.get(key)
        return float((answer or {}).get("confidence") or 0.0)

    def probabilities(self, key: str) -> dict[str, float]:
        """Every option with its share, summing to 1, keyed by name.

        A score reports its shares by level index, not by label. They are
        mapped back through the legend here so a caller never has to know
        which of the two kinds of question it asked.
        """
        answer = self.answers.get(key) or {}
        raw = answer.get("probabilities") or {}
        legend = answer.get("legend")
        if not legend:
            return {str(name): float(value) for name, value in raw.items()}
        return {
            legend.get(str(index), str(index)): float(value)
            for index, value in raw.items()
        }

    def keys(self) -> list[str]:
        """The questions that came back with an answer."""
        return sorted(self.answers)

    def raw(self, key: str) -> dict:
        """The answer exactly as the model sent it, for anything not covered
        by a reader above."""
        return dict(self.answers.get(key) or {})

    def score(self, key: str) -> Optional[float]:
        """Where on the scale the answer sits, as a number.

        The levels span 0 to len-1, and the value is continuous: ``1.99`` on
        three levels is "almost entirely the third one", ``1.4`` is between
        the second and the third. Use ``level()`` for the label and this when
        the distance itself matters — a threshold, a slider, a sort.
        """
        answer = self.answers.get(key)
        if not answer or answer.get("score") is None:
            return None
        return float(answer["score"])

    def levels(self, key: str) -> list[str]:
        """The level labels, lowest first, as the model echoed them back."""
        answer = self.answers.get(key) or {}
        legend = answer.get("legend") or {}
        return [legend[index] for index in sorted(legend, key=int)]

    def level(self, key: str) -> Optional[str]:
        """The nearest level label, which is what most callers want.

        Rounds: 1.99 and 1.6 are both the third of three levels. A caller who
        needs the distance rather than the bucket reads ``score()``.
        """
        value = self.score(key)
        labels = self.levels(key)
        if value is None or not labels:
            return None
        index = min(len(labels) - 1, max(0, round(value)))
        return labels[index]


def _shorten(text: Any, limit: int) -> str:
    """One line, no longer than ``limit``. A transcript with a newline in it
    would otherwise break the alignment of everything under it."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "\u2026"


def _state_line(state: Any) -> str:
    """The transcript in quotes when that is all the state is, else the state."""
    if isinstance(state, dict) and set(state) == {"transcript"}:
        return f'"{_shorten(state["transcript"], STATE_CHARS)}"'
    return _shorten(state, STATE_CHARS)


def _answer_line(answer: dict) -> str:
    """What came back: the answer, how sure, and any close runner-up.

    ``no (0.07)`` for a yes/no, ``none_of_these (0.99)`` for a choice,
    ``2 good (0.91)`` for a score. Runners-up follow after a dot, only when
    they got a share worth reading.
    """
    kind = answer.get("type")
    if kind == "noul":
        value = float(answer.get("noul") or 0)
        return f"{'yes' if value >= 0.5 else 'no'} ({value:.2f})"
    shares = answer.get("probabilities") or {}
    legend = answer.get("legend")
    if legend:
        shares = {legend.get(str(k), str(k)): v for k, v in shares.items()}
    if kind == "score":
        value = answer.get("score")
        label = None
        if legend and value is not None:
            labels = [legend[i] for i in sorted(legend, key=int)]
            label = labels[min(len(labels) - 1, max(0, round(float(value))))]
        head = f"{value} {label}" if label else f"{value}"
    else:
        head = str(answer.get("choice"))
    line = f"{head} ({float(answer.get('confidence') or 0):.2f})"
    ranked = sorted(shares.items(), key=lambda item: -float(item[1]))
    others = [
        f"{name} {float(value):.2f}"
        for name, value in ranked
        if str(name) != head and float(value) >= RUNNER_UP_MIN
    ][:RUNNERS_UP]
    if others:
        line += f"  · next: {', '.join(others)}"
    return line


def _log_failure(state: Any, questions: dict[str, dict], result: "DecisionResult") -> "DecisionResult":
    """A call that produced nothing, and what it was about.

    Logged as a warning rather than swallowed: the caller carries on with its
    old path and the user sees a working assistant, so without this line a
    gateway that is down looks exactly like a gateway nobody configured.
    """
    printr.print(
        f"Decision model failed after {result.seconds * 1000:.0f} ms: {result.error}\n"
        f"  asked: {', '.join(questions)}\n"
        f"  state: {_state_line(state)}",
        color=LogType.WARNING,
        server_only=True,
    )
    return result


def _log_exchange(state: Any, questions: dict[str, dict], result: "DecisionResult") -> None:
    """Every exchange, in the log file and nowhere else.

    Always, not behind debug_mode: these decisions happen before the main
    model sees anything and change what it is even asked. When a user reports
    that the wrong command fired or a name came out wrong, this is the only
    place the reason is written down, and asking them to reproduce it with a
    flag set means asking them to reproduce a 300 ms decision they cannot
    see.
    """
    lines = [
        f"Decision model {result.model or '?'} {result.seconds * 1000:.0f} ms · "
        f"{result.input_tokens:,} tok · "
        f"{_state_line(state)}"
    ]
    width = max((len(key) for key in questions), default=0)
    for key in questions:
        answer = result.answers.get(key)
        lines.append(
            f"  {key.ljust(width)}  {_answer_line(answer) if answer else 'not answered'}"
        )
    printr.print("\n".join(lines), color=LogType.SYSTEM, server_only=True)


def server_base_url(endpoint: str) -> str:
    """The server's root, whatever the user pasted.

    Servers are usually configured by their OpenAI base URL, which ends in
    ``/v1``, and the request path is added here. Both spellings work, with or
    without a trailing slash."""
    base = (endpoint or "").strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base


@dataclass
class Route:
    """Where the next call goes. ``model`` is None when the provider picks it."""

    url: str
    token: str
    model: Optional[str]


class DecisionModelClient:
    """One HTTP call per decision batch.

    The provider is read from the settings on every call, not captured at
    construction: a user who switches it, signs in or adds a key while Core
    runs expects the next utterance to follow, not the next restart.
    """

    def __init__(self, settings: Optional[Any] = None, timeout: float = DEFAULT_TIMEOUT):
        self.settings = settings
        """``SettingsConfig``: ``decision_model`` says which provider, and
        ``wingman_pro`` where the subscription lives."""
        self.timeout = timeout
        self._session = requests.Session()
        self._secret_keeper = None
        self._outage = Outage()
        self._outage_of: Optional[Route] = None

    def _secret(self, name: str) -> str:
        """A secret, read fresh: one added while Core runs counts at once."""
        if self._secret_keeper is None:
            from services.secret_keeper import SecretKeeper

            self._secret_keeper = SecretKeeper()
        return self._secret_keeper.secrets.get(name, "") or ""

    def route(self) -> tuple[Optional[Route], str]:
        """The route for the next call, or None and why there is none."""
        if self.settings is None:
            return None, "there are no settings yet"
        decision = self.settings.decision_model
        if decision.provider == DecisionModelProvider.OPENROUTER:
            token = self._secret("openrouter")
            if not token:
                return None, "there is no OpenRouter API key"
            return Route(OPENROUTER_URL, token, decision.openrouter.model or None), ""
        if decision.provider == DecisionModelProvider.SERVER:
            base = server_base_url(decision.server.endpoint)
            if not base:
                return None, "no server address is set"
            return Route(
                f"{base}/v1/systemone", self._secret(SERVER_SECRET), decision.server.model or None
            ), ""
        token = self._secret("wingman_pro")
        if not token:
            return None, "you are not signed in to the Wingman Subscription"
        return Route(f"{self.settings.wingman_pro.base_url}/api/v1/systemone", token, None), ""

    def is_ready(self) -> bool:
        return self.route()[0] is not None

    def _failed(self, state: Any, questions: dict[str, dict], route: Route, result: DecisionResult,
                status: Optional[int] = None) -> DecisionResult:
        """Into the log, and to the user when the provider they picked is really out."""
        if route != self._outage_of:
            self._outage, self._outage_of = Outage(), route
        own = self.settings.decision_model.provider != DecisionModelProvider.WINGMAN_PRO
        if own:
            name = "OpenRouter" if route.url == OPENROUTER_URL else "Your decision model server"
            reason = f"answered with an error ({status})" if status else "did not answer"
            self._outage.failed(
                f"{name} {reason}, so your main model decides alone. Please check the decision model in the settings.",
                # The key, the credit or the model: nothing that passes by itself.
                needs_the_user=status in (401, 402, 403, 404),
            )
        elif status is None or status >= 500:
            # The plan's limits and the sign-in are reported by the main model.
            self._outage.failed("The decision model of your subscription does not answer, so your main model decides alone.")
        return _log_failure(state, questions, result)

    def decide(self, state: Any, questions: dict[str, dict]) -> DecisionResult:
        """Answer every question in ``questions`` against ``state``.

        ``state`` is whatever the decision is about: a transcript, or a dict of
        several things the questions may refer to. It is sent as-is.
        """
        if not questions:
            return DecisionResult(error="no questions")

        route, reason = self.route()
        if route is None:
            return DecisionResult(error=reason)
        payload = {"state": state, "questions": questions}
        if route.model:
            payload["model"] = route.model
        headers = {"Content-Type": "application/json"}
        if route.token:
            headers["Authorization"] = f"Bearer {route.token}"

        started = time.perf_counter()
        try:
            response = self._session.post(
                route.url, headers=headers, json=payload, timeout=self.timeout
            )
        except requests.RequestException as e:
            # The pooled connection may be one the network dropped without
            # telling us: the request goes out and waits for the whole read
            # timeout. The next call starts on a fresh connection instead of
            # finding the same dead one.
            self._session.close()
            self._session = requests.Session()
            return self._failed(state, questions, route, DecisionResult(
                seconds=time.perf_counter() - started, error=str(e)))

        seconds = time.perf_counter() - started
        if not response.ok:
            return self._failed(state, questions, route, DecisionResult(
                seconds=seconds, error=f"HTTP {response.status_code}: {response.text[:300]}"),
                status=response.status_code)
        try:
            body = response.json()
        except json.JSONDecodeError as e:
            return self._failed(state, questions, route, DecisionResult(
                seconds=seconds, error=f"bad JSON: {e}"))

        self._outage.worked()

        usage = body.get("usage") or {}
        gateway = ((body.get("provider_metadata") or {}).get("gateway")) or {}
        result = DecisionResult(
            answers=body.get("answers") or {},
            seconds=seconds,
            cost=float(usage.get("cost") or gateway.get("cost") or 0.0),
            input_tokens=int(usage.get("input_tokens") or 0),
            model=str(body.get("model") or route.model or ""),
        )
        _log_exchange(state, questions, result)
        return result
