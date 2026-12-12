import json
import re
from collections.abc import Sequence
from functools import partial
from tkinter import messagebox, simpledialog, ttk

from power_tool.core import audit, runner, tasks, widgets

USERS_SCRIPT = r"""
$users = @(Get-LocalUser | ForEach-Object {
  $u = $_
  $memberOf = @()
  foreach ($g in Get-LocalGroup) {
    try {
      Get-LocalGroupMember -Group $g.Name -Member $u.Name -ErrorAction Stop | Out-Null
      $memberOf += $g.Name
    } catch {}
  }
  [ordered]@{ name = $u.Name; full = $u.FullName; enabled = [bool]$u.Enabled; groups = @($memberOf) }
})
$allGroups = @(Get-LocalGroup | ForEach-Object { [ordered]@{ name = $_.Name } })
ConvertTo-Json -InputObject ([ordered]@{ users = $users; groups = $allGroups }) -Depth 5 -Compress
"""

PREFERRED_GROUPS = ("Administrators", "Users")


def parse_data(stdout: str) -> dict:
    try:
        data = json.loads(stdout)
    except ValueError as exc:
        raise ValueError(
            f"unexpected PowerShell output: {stdout[:200]}") from exc
    if not isinstance(data, dict) or "users" not in data:
        raise ValueError("users payload missing")
    if isinstance(data["users"], dict):
        data["users"] = [data["users"]]
    if not isinstance(data["users"], list):
        raise ValueError("users payload invalid")
    if not isinstance(data.get("groups"), list):
        data["groups"] = []
    return data


def add_to_group_script(user: str, group: str) -> str:
    return (f"Add-LocalGroupMember -Group {runner.ps_quote(group)} "
            f"-Member {runner.ps_quote(user)}")


def remove_from_group_script(user: str, group: str) -> str:
    return (f"Remove-LocalGroupMember -Group {runner.ps_quote(group)} "
            f"-Member {runner.ps_quote(user)}")


def enable_user_script(user: str) -> str:
    return f"Enable-LocalUser -Name {runner.ps_quote(user)}"


def disable_user_script(user: str) -> str:
    return f"Disable-LocalUser -Name {runner.ps_quote(user)}"


def reset_password_script(user: str, password: str) -> str:
    return (f"Set-LocalUser -Name {runner.ps_quote(user)} "
            f"-Password (ConvertTo-SecureString {runner.ps_quote(password)} "
            f"-AsPlainText -Force)")


def delete_user_script(user: str) -> str:
    return f"Remove-LocalUser -Name {runner.ps_quote(user)}"


USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\- ]{0,19}$")

USERNAME_MESSAGE = ("Username must be 1–20 characters, start with a letter "
                    "or digit, and use only letters, digits, spaces, dots, "
                    "dashes or underscores.")


def validate_username(name: str) -> str | None:
    stripped = name.strip()
    if USERNAME_PATTERN.match(stripped):
        return None
    return USERNAME_MESSAGE


def validate_password(password: str, confirm: str) -> str | None:
    if not password:
        return "Password must not be empty."
    if password != confirm:
        return "Passwords do not match."
    return None


def _add_user_commands(name: str, password_expression: str,
                       to_admin: bool) -> list[str]:
    """Build the New-LocalUser scripts around a password expression.

    One builder serves both the executable scripts (quoted real password)
    and the confirm-dialog preview (literal ****), so the two shapes can
    never drift apart.
    """
    scripts = [f"New-LocalUser -Name {runner.ps_quote(name)} "
               f"-Password (ConvertTo-SecureString {password_expression} "
               f"-AsPlainText -Force) -AccountNeverExpires"]
    if to_admin:
        scripts.append(
            f"Add-LocalGroupMember "
            f"-Group {runner.ps_quote('Administrators')} "
            f"-Member {runner.ps_quote(name)}")
    return scripts


def add_user_scripts(name: str, password: str, to_admin: bool) -> list[str]:
    return _add_user_commands(name, runner.ps_quote(password), to_admin)


def add_user_display(name: str, to_admin: bool) -> list[str]:
    return _add_user_commands(name, "****", to_admin)


def gather() -> dict:
    stdout = runner.run_powershell_checked(USERS_SCRIPT, timeout=120)
    return parse_data(stdout)


def run_scripts(scripts: list[str]) -> None:
    for script in scripts:
        runner.run_powershell_checked(script, 60)


def _audited(action: str, target: str, work, redact: str = ""):
    """audit.audited around *work*; a *redact* string (a password) is
    stripped from failure details so it can never reach the log."""
    if not redact:
        return audit.audited(action, target, work)

    def run():
        try:
            value = work()
        except BaseException as exc:
            try:
                detail = str(exc)
                # ps_quote doubles single quotes, so an echoed command line
                # shows the password as 'a''b' -- redact both spellings.
                for secret in (redact, redact.replace("'", "''")):
                    detail = detail.replace(secret, "****")
                audit.record(action, target, "failed", detail)
            except BaseException:
                pass
            raise
        try:
            audit.record(action, target, "ok")
        except BaseException:
            pass
        return value

    return run


class UsersGroupsFrame(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=16)
        ttk.Label(self, text="Users & Groups",
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            self, wraplength=660, style="Dim.TLabel",
            text="Manage local accounts: group membership, password reset, "
                 "enable, disable and delete. Destructive actions ask for "
                 "confirmation first. Add User creates an account after "
                 "asking for a name and password, and shows you what it "
                 "will run first.",
        ).pack(anchor="w", pady=(6, 12))

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 8))
        self._refresh_button = ttk.Button(
            top, text="Refresh", style="Accent.TButton",
            command=self._refresh)
        self._refresh_button.pack(side="left")
        self._add_user_button = ttk.Button(
            top, text="Add User", command=self._add_user)
        self._add_user_button.pack(side="left", padx=(6, 0))
        self._action_buttons = [self._add_user_button]

        tree_row = ttk.Frame(self)
        tree_row.pack(fill="both", expand=True)
        columns = ("name", "full", "enabled", "groups")
        self._tree = ttk.Treeview(tree_row, columns=columns,
                                  show="headings", height=12)
        headings = {"name": ("Name", 150), "full": ("Full name", 180),
                    "enabled": ("Enabled", 90), "groups": ("Groups", 300)}
        for key, (label, width) in headings.items():
            self._tree.heading(key, text=label)
            self._tree.column(key, width=width, anchor="w")
        scroll = ttk.Scrollbar(tree_row, orient="vertical",
                               command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        group_row = ttk.Frame(self)
        group_row.pack(anchor="w", pady=(10, 6))
        ttk.Label(group_row, text="Group:").pack(side="left")
        self._group_combo = ttk.Combobox(
            group_row, state="readonly", width=22,
            values=list(PREFERRED_GROUPS))
        self._group_combo.pack(side="left", padx=(6, 10))
        self._group_combo.set(PREFERRED_GROUPS[0])
        for text, command in (
                ("Add to Group", self._add_to_group),
                ("Remove from Group", self._remove_from_group)):
            button = ttk.Button(group_row, text=text, command=command)
            button.pack(side="left", padx=(0, 6))
            self._action_buttons.append(button)

        account_row = ttk.Frame(self)
        account_row.pack(anchor="w", pady=(0, 6))
        for text, command in (
                ("Enable", self._enable),
                ("Disable", self._disable),
                ("Reset Password", self._reset_password),
                ("Delete", self._delete)):
            style = "Danger.TButton" if text in ("Disable", "Delete") else ""
            kwargs = {"style": style} if style else {}
            button = ttk.Button(account_row, text=text, command=command,
                                **kwargs)
            button.pack(side="left", padx=(0, 6))
            self._action_buttons.append(button)

        self.status = widgets.StatusPane(self)
        self.status.pack(fill="x", pady=(8, 0))

        self._users: list[dict] = []
        self._pending_success = ""
        self._refresh()

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        self._refresh_button.configure(state=state)
        for button in self._action_buttons:
            button.configure(state=state)

    def _refresh(self) -> None:
        self._set_busy(True)
        self.status.set_working("Loading local users...")
        tasks.BackgroundTask(
            self, work=gather, on_done=self._load_done,
            on_error=self._load_error).start()

    def _load_done(self, data: dict) -> None:
        self._set_busy(False)
        self._users = data["users"]
        for iid in self._tree.get_children():
            self._tree.delete(iid)
        for index, user in enumerate(self._users):
            groups = ", ".join(user.get("groups") or []) or "-"
            enabled = "Yes" if user.get("enabled") else "No"
            self._tree.insert("", "end", iid=str(index), values=(
                user.get("name", ""), user.get("full") or "", enabled,
                groups))
        group_names = sorted({
            str(g.get("name", "")) for g in data["groups"]
            if g.get("name")})
        preferred = [g for g in PREFERRED_GROUPS if g in group_names]
        rest = [g for g in group_names if g not in preferred]
        values = preferred + rest
        self._group_combo.configure(values=values)
        if values and self._group_combo.get() not in values:
            self._group_combo.set(values[0])
        prefix = ""
        if self._pending_success:
            prefix = f"{self._pending_success} "
            self._pending_success = ""
        self.status.set_success(
            f"{prefix}{len(self._users)} users, {len(values)} groups loaded.")

    def _load_error(self, exc: BaseException) -> None:
        self._set_busy(False)
        self._pending_success = None
        self.status.set_error(f"Loading users failed: {exc}")

    def _selected_user(self) -> str | None:
        selection = self._tree.selection()
        if not selection:
            return None
        return str(self._users[int(selection[0])]["name"])

    def _selected_group(self) -> str | None:
        value = self._group_combo.get().strip()
        return value or None

    def _start_action(self, script: str | Sequence[str], success: str,
                      audit_action: str = "", audit_target: str = "",
                      audit_redact: str = "") -> None:
        if not widgets.guard_admin(self.status):
            return
        if isinstance(script, str):
            work = partial(runner.run_powershell_checked, script, 60)
        else:
            work = partial(run_scripts, script)
        if audit_action:
            work = _audited(audit_action, audit_target, work, audit_redact)
        self._set_busy(True)
        self.status.set_working("Applying change...")
        tasks.BackgroundTask(
            self, work=work,
            on_done=lambda _: self._action_done(success),
            on_error=self._action_error).start()

    def _action_done(self, message: str) -> None:
        self._pending_success = message
        self._refresh()

    def _action_error(self, exc: BaseException) -> None:
        self._set_busy(False)
        self.status.set_error(f"Action failed: {exc}")

    def _need_user(self) -> str | None:
        user = self._selected_user()
        if user is None:
            self.status.set_warn("Select a user first.")
        return user

    def _add_to_group(self) -> None:
        user = self._need_user()
        if user is None:
            return
        group = self._selected_group()
        if group is None:
            self.status.set_warn("Pick a group first.")
            return
        self._start_action(add_to_group_script(user, group),
                           f"Added {user} to {group}.",
                           "group_add", f"{user} → {group}")

    def _remove_from_group(self) -> None:
        user = self._need_user()
        if user is None:
            return
        group = self._selected_group()
        if group is None:
            self.status.set_warn("Pick a group first.")
            return
        if not widgets.confirm(self, "Remove from group",
                               f"Remove {user} from {group}?"):
            self.status.set_idle("Cancelled.")
            return
        self._start_action(remove_from_group_script(user, group),
                           f"Removed {user} from {group}.",
                           "group_remove", f"{user} → {group}")

    def _enable(self) -> None:
        user = self._need_user()
        if user is None:
            return
        self._start_action(enable_user_script(user),
                           f"Account {user} enabled.",
                           "user_enable", user)

    def _disable(self) -> None:
        user = self._need_user()
        if user is None:
            return
        if not widgets.confirm(self, "Disable account",
                               f"Disable {user}? They will not be able "
                               "to sign in."):
            self.status.set_idle("Cancelled.")
            return
        self._start_action(disable_user_script(user),
                           f"Account {user} disabled.",
                           "user_disable", user)

    def _reset_password(self) -> None:
        user = self._need_user()
        if user is None:
            return
        if not widgets.confirm(self, "Reset password",
                               f"Reset the password for {user}?"):
            self.status.set_idle("Cancelled.")
            return
        password = simpledialog.askstring(
            "Reset password", f"New password for {user}:", show="*",
            parent=self)
        if password is None:
            self.status.set_idle("Cancelled.")
            return
        if not password:
            self.status.set_error("Password must not be empty.")
            return
        self._start_action(reset_password_script(user, password),
                           f"Password reset for {user}.",
                           "user_password_reset", user,
                           audit_redact=password)

    def _delete(self) -> None:
        user = self._need_user()
        if user is None:
            return
        if not widgets.confirm(self, "Delete account",
                               f"Permanently delete the local account "
                               f"{user}? This cannot be undone."):
            self.status.set_idle("Cancelled.")
            return
        self._start_action(delete_user_script(user),
                           f"Account {user} deleted.",
                           "user_delete", user)

    def _add_user(self) -> None:
        raw = simpledialog.askstring("Add user", "Username:", parent=self)
        if raw is None:
            self.status.set_idle("Cancelled.")
            return
        name = raw.strip()
        message = validate_username(name)
        if message:
            self.status.set_error(message)
            return
        password = simpledialog.askstring(
            "Add user", "Password:", show="*", parent=self)
        if password is None:
            self.status.set_idle("Cancelled.")
            return
        confirm_password = simpledialog.askstring(
            "Add user", "Confirm password:", show="*", parent=self)
        if confirm_password is None:
            self.status.set_idle("Cancelled.")
            return
        message = validate_password(password, confirm_password)
        if message:
            self.status.set_error(message)
            return
        to_admin = messagebox.askyesno(
            "Add user", "Add this account to the Administrators group?",
            parent=self)
        if not widgets.guard_admin(self.status):
            return
        preview = "\n".join(add_user_display(name, to_admin))
        if not widgets.confirm(
                self, "Add user",
                f"{preview}\n\nCreate this account?"):
            self.status.set_idle("Cancelled.")
            return
        self._set_busy(True)
        self.status.set_working(f"Creating user {name}...")
        tasks.BackgroundTask(
            self,
            work=_audited("user_add", name,
                          partial(run_scripts,
                                  add_user_scripts(name, password, to_admin)),
                          password),
            on_done=lambda _: self._action_done(f"User '{name}' created."),
            on_error=lambda exc: self._add_user_error(exc, password)).start()

    def _add_user_error(self, exc: BaseException, password: str) -> None:
        """Surface a creation failure without ever echoing the password."""
        self._set_busy(False)
        detail = str(exc)
        if password:
            detail = detail.replace(password, "****")
        self.status.set_error(f"Adding user failed: {detail}")


def create(parent: ttk.Frame) -> ttk.Frame:
    return UsersGroupsFrame(parent)
