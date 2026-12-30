"""Correlate this chapter's resource and skill-bar changes within one control window."""


class Changes:
    def __init__(self):
        self.before = None

    def observe(self, obs, t_ms):
        event = obs.get("event")
        phase = obs.get("phase")
        evidence = obs.get("evidence", {})
        turn = obs.get("turn")
        actor = evidence.get("current")
        old = self.before
        if (obs.get("cut") or phase in ("auto", "result") or event == "counter"
                or "matchup" in evidence or actor not in (None, "psyche")
                or (old and turn is not None and turn != old["turn"])):
            self.before = old = None
        resource = obs.get("resource", {})
        if phase == "manual" and event in ("ready", "selected"):
            self.before = None
            form = obs.get("form")
            skill, meter, full, cost = {
                "base": (3, "mana", 60, 60),
                "transcendent": (2, "souls", 19, 10),
            }.get(form, (None,) * 4)
            if (not skill or actor != "psyche" or obs.get("actor") != actor
                    or type(turn) is not int or turn <= 0
                    or obs.get("available", {}).get(skill) is not True
                    or event == "selected" and obs.get("skill") != skill):
                return obs
            if obs.get("soulburn") is True:
                # The toggle can light up the meter. Keep only an earlier clean baseline.
                if old and old["form"] == form and not old.get("cast"):
                    self.before = dict(old, selected=True, toggle=True)
                return obs
            amount = resource.get(meter)
            if type(amount) is int and 0 <= amount <= full:
                self.before = dict(turn=turn, form=form, skill=skill, meter=meter, amount=amount,
                                   cost=cost, t_ms=t_ms, selected=event == "selected")
            return obs
        if not old or phase != "transition" or event not in ("unknown", "cast"):
            return obs
        # Titleless frames may omit the form and skill, but a conflicting
        # observation must never be overwritten by the selected baseline.
        if any((event == "cast" or obs.get(key) is not None) and obs.get(key) != expected
               for key, expected in (("actor", "psyche"), ("form", old["form"]), ("skill", old["skill"]))):
            self.before = None
            return obs
        if (actor != "psyche" or turn != old["turn"] or evidence.get("bar_absent") is not True
                or t_ms <= old["t_ms"]):
            return obs
        if event == "cast":
            old["cast"] = True
        meter = old["meter"]
        after = resource.get(meter)
        if type(after) is not int or not 0 <= after <= (19 if meter == "souls" else 60):
            return obs
        net = after - old["amount"]
        matches = net == -old["cost"]
        # Missing title: require an actual selection or a previous matched banner.
        # A vanished bar alone never identifies a skill.
        if event != "cast" and (not matches or old.get("confirmed")
                                or not (old["selected"] or old.get("cast"))):
            return obs
        if matches:
            old["confirmed"] = True
        change = dict(meter=meter, before=old["amount"], after=after, net=net,
                      before_ms=old["t_ms"], after_ms=t_ms, selected=old["selected"],
                      bar_dismissed=True, inferred=event != "cast", confirmed=matches)
        result = dict(obs, event="cast", actor=actor, skill=old["skill"], form=old["form"],
                      change=change)
        if meter == "souls":
            if matches and obs.get("soulburn") is not False:
                result["soulburn"] = True
            elif matches or old.get("toggle") or obs.get("soulburn") is True or net < 0:
                change.update(conflict=True, confirmed=False)
                result["soulburn"] = None
        return result
