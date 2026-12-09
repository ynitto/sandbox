"""Fixed allowlist for factory-controlled outbound writes."""
import re


EXIT_CODE = 5
TARGET_PATTERNS = {
    "comment_issue": r"[1-9][0-9]*",
    "comment_mr": r"[1-9][0-9]*",
    "merge_mr": r"[1-9][0-9]*",
    "create_proposal_issue": r"pfactory[a-f0-9]{12}",
    "push": r"factory/issue-[1-9][0-9]*",
}


class PendingWrite(Exception):
    def __init__(self, operation, repository, target, reason):
        super().__init__("safe_outputs が書き込みを保留しました。ジャーナルの safe_output_pending を確認してください")
        self.fields = dict(operation=operation, repository=repository, target=target, reason=reason)
        self.run = None


class SafeOutputs:
    def __init__(self, section, repositories):
        if not isinstance(section, dict) or set(section) - {"enabled", "allow"}:
            raise ValueError("safe_outputs は enabled と allow を持つオブジェクトで指定してください")
        self.enabled = section.get("enabled", False)
        rules = section.get("allow", [])
        if type(self.enabled) is not bool or not isinstance(rules, list):
            raise ValueError("safe_outputs.enabled は真偽値、allow は配列で指定してください")
        self.rules = []
        for rule in rules:
            if not isinstance(rule, dict) or not all(
                isinstance(rule.get(key), str) and rule[key] for key in ("operation", "repository", "target")
            ):
                raise ValueError("safe_outputs.allow に operation、repository、target が必要です")
            operation = rule["operation"]
            keys = {"operation", "repository", "target"}
            if operation == "push":
                keys.add("push_url")
                if not isinstance(rule.get("push_url"), str) or not rule["push_url"].strip():
                    raise ValueError("safe_outputs の push 宣言には push_url が必要です")
            if (set(rule) != keys or operation not in TARGET_PATTERNS
                    or rule["repository"] not in repositories
                    or (rule["target"] != "*" and not re.fullmatch(
                        TARGET_PATTERNS[operation], rule["target"]
                    ))):
                raise ValueError("safe_outputs.allow の操作、リポジトリ、または対象が無効です")
            self.rules.append(rule.copy())

    def check(self, operation, repository, target, *, push_urls=None):
        if operation not in TARGET_PATTERNS:
            raise PendingWrite(operation, repository, target, "unknown_operation")
        # コマンド文字列は推測せず、送信直前の構造化された操作を照合する。
        # 対象や push 先が一意に確定できない場合は保留する。
        if not self.enabled:
            return
        target = str(target)
        if not re.fullmatch(TARGET_PATTERNS[operation], target):
            raise PendingWrite(operation, repository, None, "unknown_target")
        matching = [rule for rule in self.rules if rule["operation"] == operation
                    and rule["repository"] == repository and rule["target"] in (target, "*")]
        if not matching:
            raise PendingWrite(operation, repository, target, "undeclared_write")
        if operation == "push" and all(push_urls != [rule["push_url"]] for rule in matching):
            raise PendingWrite(operation, repository, target, "unexpected_push_destination")
