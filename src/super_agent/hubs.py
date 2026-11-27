from agentscope.app.hub import ClawSkillHub as NativeClawSkillHub


class ClawSkillHub(NativeClawSkillHub):
    def _to_card(self, item):
        card = super()._to_card(item)
        latest = item.get("latestVersion")
        # The library sends this value back to download(); keep the source version.
        card.version = (
            latest.get("version") if isinstance(latest, dict) else latest or item.get("version")
        )
        return card
