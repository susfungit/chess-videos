"""Deterministic verification of generated commentary.

Every check replays the claim against the chess layer's own data. A failing
check names the beat so the rewrite loop can target it precisely.
"""
from __future__ import annotations

import re

from btm.config import ProductionConfig
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc, VariationsDoc
from btm.models.content_docs import Beat, CheckReport, CheckResult, CommentaryDoc, HistoricalFactsDoc

# SAN tokens that assert a concrete move (piece letter, capture, promotion,
# castling, or check/mate suffix). Bare squares like "e4" are treated as square
# references, not move assertions.
_SAN_RE = re.compile(
    r"\b(?:O-O-O|O-O|[KQRBN][a-h1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?|[a-h]x[a-h][1-8](?:=[QRBN])?[+#]?|[a-h][1-8]=[QRBN][+#]?)\b"
)
_YEAR_RE = re.compile(r"\b1[0-9]{3}\b|\b20[0-2][0-9]\b")

_PIECE_WORDS = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}

_EVIDENCE_CLAIM_TYPES = {
    "capture", "check", "mate", "castle", "promotion", "en_passant", "pin", "hanging",
    "attack", "defense", "material", "development", "castling_rights", "open_file",
    "rook_on_open_file", "passed_pawn", "isolated_pawn", "doubled_pawn", "king_exposure",
    "forced_move", "mate_threat", "piece_on", "phase",
    "fork", "skewer", "discovered_attack",
}

_COVERING_KINDS = {"move", "challenge_reveal"}


def _strip_san(san: str) -> str:
    return san.rstrip("+#")


def _answer_leak(question_text: str, answer_san: str) -> bool:
    text = question_text.lower()
    raw = _strip_san(answer_san)
    if raw.lower() in text:
        return True
    if raw in ("O-O", "O-O-O"):
        return "castl" in text
    dest = raw.replace("x", "")[-2:] if not raw.endswith(("Q", "R", "B", "N")) else raw.split("=")[0][-2:]
    piece_word = _PIECE_WORDS.get(raw[0], "pawn") if raw[0] in _PIECE_WORDS else "pawn"
    # "queen to b3", "queen b3", "queen takes b3"
    if re.search(rf"\b{piece_word}\b[^.]{{0,20}}\b{dest}\b", text):
        return True
    return False


class Verifier:
    def __init__(self, game: GameDoc, analysis: AnalysisDoc, evidence: EvidenceDoc,
                 moments: MomentsDoc, variations: VariationsDoc,
                 facts: HistoricalFactsDoc | None, config: ProductionConfig,
                 collaboration=None, investigations=None):
        self.game = game
        self.analysis = analysis
        self.evidence = evidence
        self.moments = moments
        self.variations = variations
        self.facts = facts
        self.config = config
        self.collaboration = collaboration
        self.investigations = investigations
        self.checks: list[CheckResult] = []
        self._mainline_sans = {_strip_san(p.san) for p in game.plies}

    def _discussion(self, discussion_id):
        if self.collaboration is None:
            return None
        return next((d for d in self.collaboration.discussions
                     if d.discussion_id == discussion_id), None)

    def _investigation(self, investigation_id):
        if self.investigations is None:
            return None
        return next((i for i in self.investigations.investigations
                     if i.investigation_id == investigation_id), None)

    def _add(self, check_id: str, status: str, message: str, beat_id: str | None = None) -> None:
        self.checks.append(CheckResult(check_id=check_id, status=status, message=message, beat_id=beat_id))

    # ------------------------------------------------------------------
    def verify(self, doc: CommentaryDoc) -> CheckReport:
        self.checks = []
        self._check_coverage(doc)
        self._check_order(doc)
        for beat in doc.beats:
            self._check_beat_shape(beat)
            self._check_claims(beat)
            self._check_cues(beat)
            self._check_keywords(beat)
            self._check_sans(beat)
            self._check_history(beat)
        self._check_challenges(doc)
        self._check_variation_beats(doc)
        self._check_word_budget(doc)
        if not any(c.status == "fail" for c in self.checks):
            self._add("all", "pass", f"{len(self.checks)} checks passed")
        return CheckReport(game_id=self.game.game_id, checks=self.checks)

    # ------------------------------------------------------------------
    def _check_coverage(self, doc: CommentaryDoc) -> None:
        covered: dict[int, list[str]] = {}
        for beat in doc.beats:
            if beat.kind in _COVERING_KINDS:
                for p in beat.plies:
                    covered.setdefault(p, []).append(beat.beat_id)
        all_plies = set(range(len(self.game.plies)))
        missing = sorted(all_plies - set(covered))
        if missing:
            self._add("coverage", "fail", f"plies never explained: {missing}")
        dupes = {p: b for p, b in covered.items() if len(b) > 1}
        if dupes:
            self._add("coverage", "fail", f"plies covered more than once: {dupes}")
        if not missing and not dupes:
            self._add("coverage", "pass", f"all {len(all_plies)} plies covered exactly once")

    def _check_order(self, doc: CommentaryDoc) -> None:
        last = -1
        for beat in doc.beats:
            if beat.kind in _COVERING_KINDS and beat.plies:
                first = min(beat.plies)
                if first < last:
                    self._add("chronology", "fail",
                              f"beat covers ply {first} after ply {last} was already told", beat.beat_id)
                last = max(max(beat.plies), last)

    def _check_beat_shape(self, beat: Beat) -> None:
        if beat.kind in _COVERING_KINDS and not beat.plies:
            self._add("shape", "fail", f"{beat.kind} beat has no plies", beat.beat_id)
        if beat.kind not in _COVERING_KINDS and beat.plies:
            self._add("shape", "fail", f"{beat.kind} beat must not cover plies", beat.beat_id)
        if beat.kind == "move" and len(beat.plies) > 2:
            self._add("shape", "fail", "move beat covers more than 2 plies", beat.beat_id)
        if beat.kind == "move" and len(beat.plies) == 2 and beat.plies[1] != beat.plies[0] + 1:
            self._add("shape", "fail", "two-ply move beat must cover consecutive plies", beat.beat_id)
        if not beat.clauses or not beat.spoken_text():
            self._add("shape", "fail", "beat has no spoken text", beat.beat_id)
        if beat.kind == "variation" and not beat.variation_id:
            self._add("shape", "fail", "variation beat missing variation_id", beat.beat_id)
        if beat.kind.startswith("challenge") and not beat.challenge_id:
            self._add("shape", "fail", "challenge beat missing challenge_id", beat.beat_id)
        if beat.kind == "discussion":
            if not beat.discussion_id or beat.anchor_ply is None:
                self._add("shape", "fail", "discussion beat needs discussion_id and anchor_ply",
                          beat.beat_id)
            elif self.collaboration is not None and self._discussion(beat.discussion_id) is None:
                self._add("shape", "fail", f"unknown discussion {beat.discussion_id}", beat.beat_id)
            if beat.speaker not in ("alex", "sam"):
                self._add("shape", "fail", "discussion beats must be spoken by alex or sam",
                          beat.beat_id)
        if beat.kind == "detective":
            if not beat.investigation_id:
                self._add("shape", "fail", "detective beat missing investigation_id", beat.beat_id)
            elif self.investigations is not None and self._investigation(beat.investigation_id) is None:
                self._add("shape", "fail", f"unknown investigation {beat.investigation_id}",
                          beat.beat_id)

    def _allowed_evidence_plies(self, beat: Beat) -> set[int]:
        if beat.plies:
            allowed = set(beat.plies)
            allowed.add(min(beat.plies) - 1)  # position context before the move
            return allowed
        if beat.kind == "variation" and beat.variation_id:
            line = next((l for l in self.variations.lines if l.variation_id == beat.variation_id), None)
            if line:
                return {line.anchor_ply - 1, line.anchor_ply}
        if beat.kind == "challenge_question" and beat.challenge_id:
            ch = next((c for c in self.moments.challenges if c.challenge_id == beat.challenge_id), None)
            if ch:
                return {ch.ply_index - 1}
        if beat.kind == "discussion" and beat.anchor_ply is not None:
            return {beat.anchor_ply - 1, beat.anchor_ply}
        if beat.kind == "detective" and beat.investigation_id:
            inv = self._investigation(beat.investigation_id)
            if inv:
                return set(inv.positions_examined) | {inv.critical_ply}
        if beat.kind == "hook":
            return set(range(len(self.game.plies)))  # hook may reference the shown position
        return set()

    def _check_claims(self, beat: Beat) -> None:
        allowed_plies = self._allowed_evidence_plies(beat)
        for claim in beat.claims:
            if claim.type in _EVIDENCE_CLAIM_TYPES:
                if not claim.evidence_id:
                    self._add("claims", "fail", f"claim {claim.type} missing evidence_id", beat.beat_id)
                    continue
                ev = self.evidence.by_id(claim.evidence_id)
                if ev is None:
                    self._add("claims", "fail", f"unknown evidence id {claim.evidence_id}", beat.beat_id)
                    continue
                if ev.type != claim.type:
                    self._add("claims", "fail",
                              f"claim type {claim.type} does not match evidence {ev.evidence_id} ({ev.type})",
                              beat.beat_id)
                if allowed_plies and ev.ply_index not in allowed_plies:
                    self._add("claims", "fail",
                              f"evidence {ev.evidence_id} is about ply {ev.ply_index}, "
                              f"not this beat's position (allowed: {sorted(allowed_plies)})", beat.beat_id)
            elif claim.type == "eval":
                leader = claim.params.leader or ""
                if leader not in ("white", "black", "equal"):
                    self._add("claims", "fail", "eval claim needs params.leader", beat.beat_id)
                    continue
                ref_ply = max(beat.plies) if beat.plies else None
                if ref_ply is None and beat.kind == "variation" and beat.variation_id:
                    line = next((l for l in self.variations.lines if l.variation_id == beat.variation_id), None)
                    wp = line.eval_end.white_win_prob() if line else None
                else:
                    wp = self.analysis.plies[ref_ply].eval_after.white_win_prob() if ref_ply is not None else None
                if wp is None:
                    self._add("claims", "fail", "eval claim has no reference position", beat.beat_id)
                elif (leader == "white" and wp < 52) or (leader == "black" and wp > 48) \
                        or (leader == "equal" and (wp >= 60 or wp <= 40)):
                    self._add("claims", "fail",
                              f"eval claim says {leader} but white winning chances are {wp:.0f}%", beat.beat_id)
            elif claim.type == "best_move":
                ref = beat.plies[-1] if beat.plies else None
                ply = claim.params.ply if claim.params.ply is not None else (ref if ref is not None else -1)
                if ply < 0 or ply >= len(self.analysis.plies):
                    self._add("claims", "fail", "best_move claim has no valid ply", beat.beat_id)
                elif self.analysis.plies[ply].played_rank != 1:
                    self._add("claims", "fail",
                              f"best_move claim at ply {ply} but engine rank was "
                              f"{self.analysis.plies[ply].played_rank}", beat.beat_id)
            elif claim.type == "variation":
                if not any(l.variation_id == claim.variation_id for l in self.variations.lines):
                    self._add("claims", "fail", f"unknown variation {claim.variation_id}", beat.beat_id)
            elif claim.type == "history":
                if self.facts is None or not any(f.fact_id == claim.fact_id for f in self.facts.facts):
                    self._add("claims", "fail", f"unknown history fact {claim.fact_id}", beat.beat_id)

    def _check_cues(self, beat: Beat) -> None:
        move_cues = [c.cue for c in beat.clauses if c.cue and c.cue.type == "play_move"]
        cued_plies = [c.params.ply if c.params.ply is not None else -1 for c in move_cues]
        if beat.kind in _COVERING_KINDS:
            for p in beat.plies:
                if cued_plies.count(p) != 1:
                    self._add("cues", "fail",
                              f"ply {p} needs exactly one play_move cue in its beat", beat.beat_id)
            for p in cued_plies:
                if p not in beat.plies:
                    self._add("cues", "fail", f"play_move cue for ply {p} outside beat plies", beat.beat_id)
        elif cued_plies:
            self._add("cues", "fail", f"{beat.kind} beat cannot carry play_move cues", beat.beat_id)

        if beat.kind == "variation" and beat.variation_id:
            line = next((l for l in self.variations.lines if l.variation_id == beat.variation_id), None)
            if line:
                idxs = [c.cue.params.move_index if c.cue.params.move_index is not None else -1
                        for c in beat.clauses if c.cue and c.cue.type == "play_variation_move"]
                bad = [i for i in idxs if not 0 <= i < len(line.moves)]
                if bad:
                    self._add("cues", "fail", f"variation move_index out of range: {bad}", beat.beat_id)
                if len(set(idxs)) != len(idxs):
                    self._add("cues", "fail", "duplicate variation move cues", beat.beat_id)
                if idxs != sorted(idxs):
                    # The planner plays variation moves in line order regardless,
                    # so this is a narration/board sync nit, not a legality issue.
                    self._add("cues", "warn",
                              "variation move cues out of line order; board plays the line in order",
                              beat.beat_id)

    def _check_keywords(self, beat: Beat) -> None:
        # discussion/detective content is verified at the document level
        # (findings, lines and investigations are tool-validated upstream).
        if beat.kind not in ("move", "challenge_reveal"):
            return
        text = " " + beat.spoken_text().lower() + " "
        plys = [self.game.plies[p] for p in beat.plies]
        claim_types = {c.type for c in beat.claims}

        def ok(prop: bool, claim_names: set[str]) -> bool:
            return prop or bool(claim_types & claim_names)

        if re.search(r"\bcheckmate\b|\bmates?\b", text):
            if not ok(any(p.is_mate for p in plys), {"mate", "mate_threat", "variation"}):
                self._add("keywords", "fail",
                          "mentions mate but no covered ply mates and no mate claim", beat.beat_id)
        if re.search(r"\bcheck\b", text):
            # Also truthful when this beat RESPONDS to a check given just before it.
            prev = min(beat.plies) - 1 if beat.plies else -1
            responding = prev >= 0 and self.game.plies[prev].is_check
            if not ok(any(p.is_check for p in plys) or responding, {"check", "variation"}):
                self._add("keywords", "fail",
                          "mentions check but no covered ply gives or answers a check and no check claim "
                          "- fix: delete the word, reword, or attach the claim that proves it",
                          beat.beat_id)
        if re.search(r"\bcaptures?\b|\btakes\b|\btook\b", text):
            if not ok(any(p.is_capture for p in plys), {"capture", "en_passant", "variation", "hanging", "attack", "mate_threat"}):
                self._add("keywords", "fail",
                          "mentions a capture but no covered ply captures and no supporting claim", beat.beat_id)
        if re.search(r"\bcastles?\b|\bcastling\b|\bcastled\b", text):
            if not ok(any(p.is_castle for p in plys), {"castle", "castling_rights", "variation"}):
                self._add("keywords", "fail",
                          "mentions castling but no covered ply castles and no castle claim", beat.beat_id)
        for word, claim_type in (("fork", "fork"), ("skewer", "skewer"),
                                 (r"discovered (attack|check)", "discovered_attack")):
            if re.search(rf"\b{word}s?\b", text) and not ok(False, {claim_type, "variation"}):
                self._add("keywords", "fail",
                          f"mentions a {claim_type.replace('_', ' ')} without a {claim_type} claim",
                          beat.beat_id)
        if re.search(r"\bpinn?(s|ed|ing)?\b", text):
            if not ok(False, {"pin", "variation"}):
                self._add("keywords", "fail", "mentions a pin without a pin claim", beat.beat_id)

        # Uniqueness language must be engine-verified.
        if re.search(r"\bonly (move|defen[cs]e|way|reply|saving)\b|\bthe only\b|\bnothing else\b", text):
            pa_tags = {t for p in beat.plies for t in self.analysis.plies[p].tags}
            is_forced = any(self.analysis.plies[p].forced for p in beat.plies)
            unique_challenge = False
            if beat.challenge_id:
                ch = next((c for c in self.moments.challenges if c.challenge_id == beat.challenge_id), None)
                unique_challenge = bool(ch and len(ch.acceptable_uci) == 1)
            if not (is_forced or "only_move" in pa_tags or unique_challenge
                    or {"forced_move", "variation"} & {c.type for c in beat.claims}):
                self._add("keywords", "fail",
                          "claims a move is the only option but the engine analysis does not verify "
                          "uniqueness - soften the wording or remove the claim", beat.beat_id)

    def _allowed_sans(self, beat: Beat) -> set[str]:
        allowed: set[str] = set()
        for p in beat.plies:
            allowed.add(_strip_san(self.game.plies[p].san))
            for cand in self.analysis.plies[p].candidates:
                allowed.add(_strip_san(cand.san))
                allowed.update(_strip_san(s) for s in cand.pv_san[:4])
            if p + 1 < len(self.game.plies):
                allowed.add(_strip_san(self.game.plies[p + 1].san))  # brief preview of the reply
        if beat.variation_id:
            line = next((l for l in self.variations.lines if l.variation_id == beat.variation_id), None)
            if line:
                allowed.update(_strip_san(m.san) for m in line.moves)
                allowed.add(_strip_san(self.game.plies[line.anchor_ply].san))
        if beat.challenge_id:
            ch = next((c for c in self.moments.challenges if c.challenge_id == beat.challenge_id), None)
            if ch and beat.kind == "challenge_reveal":
                allowed.add(_strip_san(ch.answer_san))
                for cand in self.analysis.plies[ch.ply_index].candidates:
                    allowed.add(_strip_san(cand.san))
                    allowed.update(_strip_san(s) for s in cand.pv_san[:4])
        if beat.kind in ("lessons", "outro", "hook", "intro"):
            allowed |= self._mainline_sans
        if beat.kind == "discussion" and beat.anchor_ply is not None:
            p = beat.anchor_ply
            allowed.add(_strip_san(self.game.plies[p].san))
            for cand in self.analysis.plies[p].candidates:
                allowed.add(_strip_san(cand.san))
                allowed.update(_strip_san(s) for s in cand.pv_san[:4])
            disc = self._discussion(beat.discussion_id or "")
            if disc:
                for finding in (disc.finding_alex, disc.finding_sam):
                    for line in finding.proposed_lines:
                        allowed.update(_strip_san(s) for s in line.san_line)
        if beat.kind == "detective" and beat.investigation_id:
            inv = self._investigation(beat.investigation_id)
            if inv:
                for p in list(inv.positions_examined) + [inv.critical_ply]:
                    if 0 <= p < len(self.game.plies):
                        allowed.add(_strip_san(self.game.plies[p].san))
                        for cand in self.analysis.plies[p].candidates:
                            allowed.add(_strip_san(cand.san))
                for line in inv.alternatives:
                    allowed.update(_strip_san(s) for s in line.san_line)
        return allowed

    def _check_sans(self, beat: Beat) -> None:
        if beat.kind == "challenge_question":
            return  # handled by the spoiler check
        allowed = self._allowed_sans(beat)
        for token in _SAN_RE.findall(beat.spoken_text()):
            if _strip_san(token) not in allowed:
                self._add("moves_spoken", "fail",
                          f"narration names move {token} which is not part of this beat's verified material",
                          beat.beat_id)

    def _check_history(self, beat: Beat) -> None:
        text = beat.spoken_text()
        if _YEAR_RE.search(text):
            has_valid_history = any(
                c.type == "history" and self.facts is not None
                and any(f.fact_id == c.fact_id for f in self.facts.facts)
                for c in beat.claims
            )
            if not has_valid_history:
                self._add("history", "fail",
                          "mentions a year without a verified history claim", beat.beat_id)

    def _check_challenges(self, doc: CommentaryDoc) -> None:
        for ch in self.moments.challenges:
            q = [b for b in doc.beats if b.kind == "challenge_question" and b.challenge_id == ch.challenge_id]
            r = [b for b in doc.beats if b.kind == "challenge_reveal" and b.challenge_id == ch.challenge_id]
            if len(q) != 1 or len(r) != 1:
                self._add("challenges", "fail",
                          f"{ch.challenge_id}: need exactly one question and one reveal beat "
                          f"(got {len(q)}/{len(r)})")
                continue
            if doc.beats.index(q[0]) > doc.beats.index(r[0]):
                self._add("challenges", "fail", f"{ch.challenge_id}: question after reveal", q[0].beat_id)
            if _answer_leak(q[0].spoken_text(), ch.answer_san):
                self._add("challenges", "fail",
                          f"{ch.challenge_id}: question text leaks the answer {ch.answer_san}", q[0].beat_id)
            if ch.ply_index not in r[0].plies:
                self._add("challenges", "fail",
                          f"{ch.challenge_id}: reveal beat must cover ply {ch.ply_index}", r[0].beat_id)

    def _check_variation_beats(self, doc: CommentaryDoc) -> None:
        for line in self.variations.lines:
            beats = [b for b in doc.beats if b.variation_id == line.variation_id]
            if not beats:
                self._add("variations", "warn", f"{line.variation_id} never presented")
                continue
            # The variation must be told before its anchor move is played.
            anchor_beat_pos = next(
                (i for i, b in enumerate(doc.beats) if line.anchor_ply in b.plies), None
            )
            var_pos = doc.beats.index(beats[0])
            if anchor_beat_pos is not None and var_pos > anchor_beat_pos:
                self._add("variations", "fail",
                          f"{line.variation_id} shown after its anchor move was already played",
                          beats[0].beat_id)

    def _check_word_budget(self, doc: CommentaryDoc) -> None:
        total = sum(b.word_count() for b in doc.beats)
        budget = self.config.word_budget
        if total > budget * 1.25:
            self._add("budget", "fail", f"script is {total} words, over hard cap {int(budget * 1.25)}")
        elif total > budget * 1.1:
            self._add("budget", "warn", f"script is {total} words vs budget {budget}")
        else:
            self._add("budget", "pass", f"script is {total} words (budget {budget})")


def verify_commentary(doc: CommentaryDoc, game: GameDoc, analysis: AnalysisDoc,
                      evidence: EvidenceDoc, moments: MomentsDoc, variations: VariationsDoc,
                      facts: HistoricalFactsDoc | None, config: ProductionConfig,
                      collaboration=None, investigations=None) -> CheckReport:
    return Verifier(game, analysis, evidence, moments, variations, facts, config,
                    collaboration=collaboration, investigations=investigations).verify(doc)
