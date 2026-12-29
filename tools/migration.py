#!/usr/bin/env python3
"""Offline migration inventory comparison. Never contacts or modifies a hub."""
import argparse
import json
import re
import sys
import uuid
from pathlib import Path


class ManifestError(ValueError):
    """The inventory is incomplete, ambiguous or not normalized."""


TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,255}\Z")
ROLES = {"manager", "coordinator"}
OPERATIONS = {"send", "reply"}
MESSAGE_STATES = {"pending", "in_flight", "uncertain"}


def token(value, label):
    if not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise ManifestError(f"{label}: expected a nonempty opaque ASCII identifier")
    return value


def obj(value, required, label):
    if not isinstance(value, dict) or set(value) != set(required):
        raise ManifestError(f"{label}: expected exactly the fields {', '.join(sorted(required))}")
    return value


def array(value, label):
    if not isinstance(value, list):
        raise ManifestError(f"{label}: expected array")
    return value


def enumset(value, choices, label):
    out = set()
    for item in array(value, label):
        if not isinstance(item, str) or item not in choices or item in out:
            raise ManifestError(f"{label}: duplicate or unknown value")
        out.add(item)
    return out


def inventory(value, label):
    raw = obj(value, {"sessions", "grants", "reply_policy"}, label)
    policy = raw["reply_policy"]
    if not isinstance(policy, str) or policy not in {"none", "single_use_delivered", "legacy_explicit_or_other"}:
        raise ManifestError(f"{label}: unknown reply_policy")
    if label == "proposed" and policy != "single_use_delivered":
        raise ManifestError("proposed: V0.1 requires single_use_delivered reply_policy")
    sessions, identities, grants = {}, set(), set()
    for index, row in enumerate(array(raw["sessions"], label + ".sessions")):
        where = f"{label}.sessions[{index}]"
        row = obj(row, {"ref", "kind", "instance", "native_id", "roles"}, where)
        ref = token(row["ref"], where + ".ref")
        if label == "proposed":
            try:
                if ref != "ah:" + str(uuid.UUID(ref.removeprefix("ah:"))):
                    raise ValueError
            except ValueError:
                raise ManifestError(f"{where}: proposed ref must be canonical ah:<uuid>") from None
        ident = (
            token(row["kind"], where + ".kind"),
            token(row["instance"], where + ".instance"),
            token(row["native_id"], where + ".native_id"),
        )
        if ident[0] not in {"dsh", "codex"}:
            raise ManifestError(f"{where}: unknown adapter kind")
        if ref in sessions or ident in identities:
            raise ManifestError(f"{where}: duplicate reference or overlapping native identity")
        identities.add(ident)
        roles = enumset(row["roles"], ROLES, where + ".roles")
        if label == "proposed" and roles:
            raise ManifestError(f"{where}: V0.1 has no generic manager/coordinator session role")
        sessions[ref] = (ident, roles)
    for index, row in enumerate(array(raw["grants"], label + ".grants")):
        where = f"{label}.grants[{index}]"
        row = obj(row, {"source", "target", "operations"}, where)
        source, target = token(row["source"], where + ".source"), token(row["target"], where + ".target")
        if source not in sessions or target not in sessions or source == target:
            raise ManifestError(f"{where}: unknown endpoint or self-pair")
        ops = enumset(row["operations"], OPERATIONS, where + ".operations")
        if "reply" in ops and (label == "proposed" or policy != "legacy_explicit_or_other"):
            raise ManifestError(f"{where}: standalone reply grant contradicts reply_policy")
        if not ops:
            raise ManifestError(f"{where}: grant must specify an operation")
        if any(a == source and b == target for a, b, _ in grants):
            raise ManifestError(f"{where}: duplicate directional grant")
        grants.update((source, target, op) for op in ops)
    return sessions, grants, policy


def compare(manifest):
    manifest = obj(manifest, {"schema_version", "old", "proposed", "mapping", "outstanding"}, "manifest")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ManifestError("unsupported normalized schema_version")
    old, old_grants, old_reply = inventory(manifest["old"], "old")
    new, new_grants, new_reply = inventory(manifest["proposed"], "proposed")
    mapping, reverse = {}, set()
    for index, row in enumerate(array(manifest["mapping"], "mapping")):
        where = f"mapping[{index}]"
        row = obj(row, {"old_ref", "uid"}, where)
        a, b = token(row["old_ref"], where + ".old_ref"), token(row["uid"], where + ".uid")
        if a not in old or b not in new:
            raise ManifestError(f"{where}: unknown mapping endpoint")
        if a in mapping or b in reverse:
            raise ManifestError(f"{where}: ambiguous or overlapping mapping")
        if old[a][0] != new[b][0]:
            raise ManifestError(f"{where}: stable native identity/instance mismatch")
        mapping[a] = b
        reverse.add(b)
    def grant_row(triple):
        a, b, operation = triple
        return {"source": a, "target": b, "operation": operation}
    mapped = set()
    unmapped_grants = []
    for a, b, operation in sorted(old_grants):
        if a not in mapping or b not in mapping:
            unmapped_grants.append(grant_row((a, b, operation)))
        else:
            mapped.add((mapping[a], mapping[b], operation))
    role_changes = []
    for a, b in sorted(mapping.items()):
        before, after = old[a][1], new[b][1]
        if before != after:
            role_changes.append({
                "old_ref": a, "uid": b,
                "removed": sorted(before - after), "added": sorted(after - before),
            })
    for b in sorted(set(new) - reverse):
        if new[b][1]:
            role_changes.append({"old_ref": None, "uid": b, "removed": [], "added": sorted(new[b][1])})
    seen = set()
    outstanding = []
    for index, row in enumerate(array(manifest["outstanding"], "outstanding")):
        where = f"outstanding[{index}]"
        row = obj(row, {"message_ref", "source", "target", "state"}, where)
        ref = token(row["message_ref"], where + ".message_ref")
        a, b = token(row["source"], where + ".source"), token(row["target"], where + ".target")
        state = row["state"]
        if ref in seen or not isinstance(state, str) or state not in MESSAGE_STATES:
            raise ManifestError(f"{where}: unknown state or duplicate message_ref")
        seen.add(ref)
        # An unknown old endpoint is itself a blocker. Preserve only explicit opaque refs.
        outstanding.append({
            "message_ref": ref, "old_source": a, "old_target": b, "state": state,
            "mapped_source": mapping.get(a), "mapped_target": mapping.get(b),
            "unknown_endpoint": a not in old or b not in old,
            "requires_manual_reconcile": True,
        })
    retained = mapped & new_grants
    removed = mapped - new_grants
    added = new_grants - mapped
    unmapped_old = sorted(set(old) - set(mapping))
    unmapped_new = sorted(set(new) - reverse)
    blockers = []
    if unmapped_old or unmapped_new:
        blockers.append("unmapped_identities")
    if unmapped_grants or removed or added:
        blockers.append("directional_privilege_difference")
    if old_reply != new_reply:
        blockers.append("reply_policy_difference")
    if role_changes:
        blockers.append("manager_or_coordinator_role_difference")
    if outstanding:
        blockers.append("outstanding_messages_require_manual_reconciliation")
    return {
        "dry_run": True,
        "status": "blocked" if blockers else "inventory_match",
        "blockers": blockers,
        "unmapped_old_refs": unmapped_old,
        "unmapped_proposed_uids": unmapped_new,
        "retained_authorized_operations": [grant_row(g) for g in sorted(retained)],
        "removed_authorized_operations": [grant_row(g) for g in sorted(removed)],
        "added_authorized_operations_REVIEW_ONLY": [grant_row(g) for g in sorted(added)],
        "unmapped_old_authorized_operations": unmapped_grants,
        "reply_differences": {
            "old_policy": old_reply,
            "proposed_policy": new_reply,
            "removed": [grant_row(g) for g in sorted(removed) if g[2] == "reply"],
            "added": [grant_row(g) for g in sorted(added) if g[2] == "reply"],
            "unmapped": [g for g in unmapped_grants if g["operation"] == "reply"],
        },
        "role_changes_REVIEW_ONLY": role_changes,
        "outstanding_RECONCILE_ONLY": sorted(outstanding, key=lambda x: x["message_ref"]),
        "warning": "Not an import plan or proof of delivery. No live grant, credential or queue change authorized.",
    }


def strict_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ManifestError("duplicate JSON object key")
        result[key] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="manually normalized, redacted local JSON manifest")
    args = parser.parse_args(argv)
    try:
        # Input only. No auto-detection of legacy files, no write/output-path option.
        with args.manifest.open("r", encoding="utf-8") as source:
            result = compare(json.load(source, object_pairs_hook=strict_json_object))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        # OSError/JSON errors may include paths or input snippets. Do not echo them.
        error = str(exc) if isinstance(exc, ManifestError) else type(exc).__name__
        print(f"migration: invalid manifest: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result["blockers"] else 0


if __name__ == "__main__":
    sys.exit(main())
