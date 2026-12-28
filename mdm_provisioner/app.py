"""Tkinter GUI for the MDM Device Owner provisioner.

Layout:
  Device panel   -> pick which adb device/serial to target
  Profile panel  -> pick / edit which MDM APK+component to provision
  Preflight panel-> read-only diagnostics (existing owner, lock screen, accounts)
  Action panel   -> dry-run preview, Provision button, fallback action buttons
  Log panel      -> live, scrollable, also mirrored to a session log file

All `adb`/`dpm` calls run on a background thread so the GUI never freezes;
results are pushed back to the main thread through a thread-safe queue.
"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import List, Optional

from . import adb, workflow
from .logging_setup import FileLogger, new_log_path
from .parsing import DpmFailure
from .profiles import MdmProfile, load_profiles, profiles_path, save_profiles
from .workflow import StepOutcome

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ProvisionerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Android MDM Device Owner Provisioner")
        self.geometry("920x760")
        self.minsize(820, 650)

        self.log_queue: "queue.Queue[str]" = queue.Queue()
        self.file_logger = FileLogger(new_log_path(APP_DIR))

        self.profiles: List[MdmProfile] = load_profiles()
        self.selected_profile_index = tk.IntVar(value=0)

        self.devices: List[adb.Device] = []
        self.selected_device = tk.StringVar(value="")

        self.dry_run_var = tk.BooleanVar(value=True)
        self.worker_running = False

        self._build_widgets()
        self.after(200, self._refresh_devices)
        self.after(100, self._drain_log_queue)

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_widgets(self):
        pad = {"padx": 8, "pady": 6}

        device_frame = ttk.LabelFrame(self, text="1. Device")
        device_frame.pack(fill="x", **pad)
        self.device_combo = ttk.Combobox(device_frame, textvariable=self.selected_device, state="readonly", width=60)
        self.device_combo.pack(side="left", padx=6, pady=6)
        ttk.Button(device_frame, text="Refresh", command=self._refresh_devices).pack(side="left", padx=6)
        self.device_status_label = ttk.Label(device_frame, text="No device selected")
        self.device_status_label.pack(side="left", padx=10)

        profile_frame = ttk.LabelFrame(self, text="2. MDM profile (which APK/component to provision)")
        profile_frame.pack(fill="x", **pad)

        top_row = ttk.Frame(profile_frame)
        top_row.pack(fill="x", padx=6, pady=4)
        self.profile_combo = ttk.Combobox(top_row, state="readonly", width=40)
        self.profile_combo.pack(side="left")
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)
        ttk.Button(top_row, text="New", command=self._new_profile).pack(side="left", padx=4)
        ttk.Button(top_row, text="Delete", command=self._delete_profile).pack(side="left", padx=4)
        ttk.Button(top_row, text="Save changes", command=self._save_current_profile).pack(side="left", padx=4)

        form = ttk.Frame(profile_frame)
        form.pack(fill="x", padx=6, pady=4)

        self.name_var = tk.StringVar()
        self.package_var = tk.StringVar()
        self.receiver_var = tk.StringVar()
        self.apk_var = tk.StringVar()
        self.notes_text: Optional[tk.Text] = None

        self._labeled_entry(form, "Name", self.name_var, 0)
        self._labeled_entry(form, "Package", self.package_var, 1)
        self._labeled_entry(form, "Admin receiver", self.receiver_var, 2)

        ttk.Label(form, text="APK path (optional)").grid(row=3, column=0, sticky="w", padx=4, pady=2)
        apk_row = ttk.Frame(form)
        apk_row.grid(row=3, column=1, sticky="we", padx=4, pady=2)
        ttk.Entry(apk_row, textvariable=self.apk_var, width=50).pack(side="left", fill="x", expand=True)
        ttk.Button(apk_row, text="Browse...", command=self._browse_apk).pack(side="left", padx=4)
        ttk.Button(apk_row, text="Detect receiver from device", command=self._detect_receiver).pack(side="left", padx=4)

        ttk.Label(form, text="Notes").grid(row=4, column=0, sticky="nw", padx=4, pady=2)
        self.notes_text = tk.Text(form, height=3, width=60)
        self.notes_text.grid(row=4, column=1, sticky="we", padx=4, pady=2)

        form.columnconfigure(1, weight=1)

        preflight_frame = ttk.LabelFrame(self, text="3. Preflight check (read-only — safe to run anytime)")
        preflight_frame.pack(fill="x", **pad)
        ttk.Button(preflight_frame, text="Run preflight check", command=self._run_preflight).pack(side="left", padx=6, pady=6)
        self.preflight_summary = ttk.Label(preflight_frame, text="Not run yet.", justify="left")
        self.preflight_summary.pack(side="left", padx=10)

        action_frame = ttk.LabelFrame(self, text="4. Provision")
        action_frame.pack(fill="x", **pad)
        ttk.Checkbutton(action_frame, text="Dry run (show commands, change nothing)", variable=self.dry_run_var).pack(side="left", padx=6, pady=6)
        self.provision_btn = ttk.Button(action_frame, text="Provision Device Owner", command=self._on_provision_clicked)
        self.provision_btn.pack(side="left", padx=6)

        fallback_frame = ttk.LabelFrame(self, text="Fallback actions (use when a specific failure points you here)")
        fallback_frame.pack(fill="x", **pad)
        ttk.Button(fallback_frame, text="Mark setup complete", command=self._on_mark_setup_complete).pack(side="left", padx=6, pady=6)
        ttk.Button(fallback_frame, text="Try adb root", command=self._on_try_adb_root).pack(side="left", padx=6)
        ttk.Button(fallback_frame, text="Attempt remove-active-admin", command=self._on_remove_active_admin).pack(side="left", padx=6)
        ttk.Button(fallback_frame, text="Choose packages to disable manually...", command=self._on_manual_disable_dialog).pack(side="left", padx=6)

        log_frame = ttk.LabelFrame(self, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_widget = scrolledtext.ScrolledText(log_frame, height=18, state="disabled", wrap="word")
        self.log_widget.pack(fill="both", expand=True, padx=6, pady=6)

        self._refresh_profile_combo()

    def _labeled_entry(self, parent, label, var, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(parent, textvariable=var, width=60).grid(row=row, column=1, sticky="we", padx=4, pady=2)

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------
    def log(self, msg: str):
        self.log_queue.put(msg)
        self.file_logger(msg)

    def _drain_log_queue(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                self.log_widget.configure(state="normal")
                self.log_widget.insert("end", msg + "\n")
                self.log_widget.see("end")
                self.log_widget.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(100, self._drain_log_queue)

    # ------------------------------------------------------------------
    # Device handling
    # ------------------------------------------------------------------
    def _refresh_devices(self):
        try:
            self.devices = adb.list_devices()
        except adb.AdbNotFoundError as exc:
            messagebox.showerror("adb not found", str(exc))
            self.devices = []
        values = [f"{d.serial}  [{d.state}]  {d.extra}".strip() for d in self.devices]
        self.device_combo["values"] = values
        if values and not self.selected_device.get():
            self.device_combo.current(0)
        self._update_device_status()

    def _update_device_status(self):
        dev = self._current_device()
        if dev is None:
            self.device_status_label.config(text="No device selected")
        elif dev.is_ready:
            self.device_status_label.config(text=f"Ready: {dev.serial}")
        else:
            self.device_status_label.config(
                text=f"NOT ready ({dev.state}) — check USB debugging authorization on the device"
            )

    def _current_device(self) -> Optional[adb.Device]:
        idx = self.device_combo.current()
        if idx is None or idx < 0 or idx >= len(self.devices):
            return None
        return self.devices[idx]

    # ------------------------------------------------------------------
    # Profile handling
    # ------------------------------------------------------------------
    def _refresh_profile_combo(self):
        self.profile_combo["values"] = [p.name for p in self.profiles]
        if self.profiles:
            self.profile_combo.current(0)
            self._load_profile_into_form(0)

    def _on_profile_selected(self, _event=None):
        idx = self.profile_combo.current()
        self._load_profile_into_form(idx)

    def _load_profile_into_form(self, idx: int):
        if idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        self.name_var.set(p.name)
        self.package_var.set(p.package)
        self.receiver_var.set(p.admin_receiver)
        self.apk_var.set(p.apk_path)
        self.notes_text.delete("1.0", "end")
        self.notes_text.insert("1.0", p.notes)

    def _current_profile_from_form(self) -> MdmProfile:
        return MdmProfile(
            name=self.name_var.get().strip() or "Unnamed profile",
            package=self.package_var.get().strip(),
            admin_receiver=self.receiver_var.get().strip(),
            apk_path=self.apk_var.get().strip(),
            notes=self.notes_text.get("1.0", "end").strip(),
        )

    def _new_profile(self):
        self.profiles.append(MdmProfile(name="New profile", package="", admin_receiver=""))
        save_profiles(self.profiles)
        self._refresh_profile_combo()
        self.profile_combo.current(len(self.profiles) - 1)
        self._load_profile_into_form(len(self.profiles) - 1)

    def _delete_profile(self):
        idx = self.profile_combo.current()
        if idx < 0:
            return
        if not messagebox.askyesno("Delete profile", f"Delete '{self.profiles[idx].name}'?"):
            return
        del self.profiles[idx]
        save_profiles(self.profiles)
        self._refresh_profile_combo()

    def _save_current_profile(self):
        idx = self.profile_combo.current()
        if idx < 0:
            return
        self.profiles[idx] = self._current_profile_from_form()
        save_profiles(self.profiles)
        self._refresh_profile_combo()
        self.profile_combo.current(idx)
        self.log(f"Saved profile '{self.profiles[idx].name}' to {profiles_path()}")

    def _browse_apk(self):
        path = filedialog.askopenfilename(title="Select MDM agent APK", filetypes=[("APK files", "*.apk"), ("All files", "*.*")])
        if path:
            self.apk_var.set(path)

    def _detect_receiver(self):
        dev = self._current_device()
        pkg = self.package_var.get().strip()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return
        if not pkg:
            messagebox.showwarning("No package", "Enter the package name first.")
            return
        from .parsing import find_candidate_admin_receivers
        res = adb.dump_package(dev.serial, pkg)
        self.log(f"$ {' '.join(res.args)}")
        candidates = find_candidate_admin_receivers(res.combined, pkg)
        if not candidates:
            messagebox.showinfo(
                "No candidates found",
                "Couldn't auto-detect a receiver. Make sure the APK is installed "
                "on this device, or check the vendor's enrollment docs for the "
                "exact component name.",
            )
            return
        if len(candidates) == 1:
            self.receiver_var.set(candidates[0])
            self.log(f"Detected receiver: {candidates[0]}")
        else:
            choice = _choose_from_list(self, "Choose admin receiver", candidates)
            if choice:
                self.receiver_var.set(choice)

    # ------------------------------------------------------------------
    # Preflight
    # ------------------------------------------------------------------
    def _run_preflight(self):
        dev = self._current_device()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return
        self.log("--- Preflight check ---")

        def task():
            info = workflow.preflight(dev.serial, self.log)
            owner = info.get("existing_device_owner")
            lock = info.get("lock_screen_secure")
            accounts = info.get("accounts") or []
            summary = (
                f"Android {info.get('android_version')} (SDK {info.get('sdk_level')})  |  "
                f"Device Owner: {owner or 'none detected'}  |  "
                f"Lock screen secure: {lock if lock is not None else 'unknown'}  |  "
                f"Accounts: {len(accounts)}"
            )
            self.after(0, lambda: self.preflight_summary.config(text=summary))

        threading.Thread(target=task, daemon=True).start()

    # ------------------------------------------------------------------
    # Main provisioning action
    # ------------------------------------------------------------------
    def _on_provision_clicked(self):
        dev = self._current_device()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return
        profile = self._current_profile_from_form()
        if not profile.package or not profile.admin_receiver:
            messagebox.showwarning("Incomplete profile", "Package and admin receiver are both required.")
            return

        dry_run = self.dry_run_var.get()
        if not dry_run:
            preview = (
                f"Target device: {dev.serial}\n"
                f"Profile: {profile.name}\n"
                f"Component: {profile.component}\n"
            )
            if profile.apk_path:
                preview += f"Will install: {profile.apk_path}\n"
            preview += (
                "\nIf the device currently has accounts on it, this tool will "
                "TEMPORARILY disable the owning package(s) (e.g. Google Play "
                "services), attempt provisioning, then re-enable them "
                "immediately afterward — it will not remove any account.\n\n"
                "Continue?"
            )
            if not messagebox.askyesno("Confirm", preview):
                return

        self._set_busy(True)

        def task():
            try:
                result = workflow.run_full_workflow(
                    dev.serial,
                    profile,
                    log=self.log,
                    install_apk=bool(profile.apk_path),
                    auto_disable_accounts=True,
                    dry_run=dry_run,
                )
                self.after(0, lambda: self._handle_result(dev.serial, profile, result))
            finally:
                self.after(0, lambda: self._set_busy(False))

        threading.Thread(target=task, daemon=True).start()

    def _handle_result(self, serial: str, profile: MdmProfile, result: workflow.ProvisionResult):
        if result.success:
            messagebox.showinfo("Success", f"Device Owner set for {profile.name}.")
            return
        if result.message == "dry run only":
            return  # already logged
        if result.outcome == StepOutcome.NEEDS_USER_DECISION:
            if result.failure == DpmFailure.ACCOUNTS_PRESENT and not result.candidate_packages_to_disable:
                if messagebox.askyesno(
                    "Pick packages manually?",
                    "Automatic detection couldn't map the account(s) to a "
                    "package. Open the manual picker now?",
                ):
                    self._on_manual_disable_dialog(prefill_accounts=result.accounts)
                return
            messagebox.showwarning("Needs a decision", result.message or "See log for details.")
        else:
            messagebox.showerror("Failed", result.message or "See log for details.")

    # ------------------------------------------------------------------
    # Fallback actions
    # ------------------------------------------------------------------
    def _on_mark_setup_complete(self):
        dev = self._current_device()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return
        workflow.mark_setup_complete(dev.serial, self.log)

    def _on_try_adb_root(self):
        dev = self._current_device()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return

        def task():
            ok = workflow.try_adb_root(dev.serial, self.log)
            self.after(0, self._refresh_devices)
            if not ok:
                self.after(0, lambda: messagebox.showinfo(
                    "adb root",
                    "This build likely doesn't support adbd running as root "
                    "(common on production/user builds). That's expected on "
                    "most consumer devices.",
                ))

        threading.Thread(target=task, daemon=True).start()

    def _on_remove_active_admin(self):
        dev = self._current_device()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return
        profile = self._current_profile_from_form()
        if not messagebox.askyesno(
            "Attempt remove-active-admin",
            "This only works if the currently-registered admin is test-only "
            "(debug builds). On a production-signed MDM app it will fail — "
            "that's expected, not a bug. Continue?",
        ):
            return

        def task():
            res = workflow.try_remove_active_admin(dev.serial, profile.package, profile.admin_receiver, self.log)
            if res.success:
                self.after(0, lambda: messagebox.showinfo("Removed", "Active admin removed. You can retry provisioning now."))

        threading.Thread(target=task, daemon=True).start()

    def _on_manual_disable_dialog(self, prefill_accounts=None):
        dev = self._current_device()
        if dev is None or not dev.is_ready:
            messagebox.showwarning("No device", "Select a ready device first.")
            return
        profile = self._current_profile_from_form()

        top = tk.Toplevel(self)
        top.title("Choose packages to disable")
        top.geometry("520x360")

        msg = "Enter package names to temporarily disable, one per line.\n"
        if prefill_accounts:
            names = ", ".join(f"{a.name} ({a.account_type})" for a in prefill_accounts)
            msg += f"Accounts currently on device: {names}\n"
        msg += "Common one: com.google.android.gms"
        ttk.Label(top, text=msg, wraplength=480, justify="left").pack(padx=10, pady=8, anchor="w")

        text = tk.Text(top, height=8)
        text.pack(fill="both", expand=True, padx=10, pady=4)
        text.insert("1.0", "com.google.android.gms")

        def run_with_packages():
            pkgs = [line.strip() for line in text.get("1.0", "end").splitlines() if line.strip()]
            if not pkgs:
                messagebox.showwarning("Nothing entered", "Enter at least one package.")
                return
            top.destroy()
            self._set_busy(True)

            def task():
                try:
                    result = workflow.run_full_workflow(
                        dev.serial,
                        profile,
                        log=self.log,
                        install_apk=False,
                        auto_disable_accounts=True,
                        packages_to_disable_override=pkgs,
                        dry_run=False,
                    )
                    self.after(0, lambda: self._handle_result(dev.serial, profile, result))
                finally:
                    self.after(0, lambda: self._set_busy(False))

            threading.Thread(target=task, daemon=True).start()

        ttk.Button(top, text="Disable these and retry provisioning", command=run_with_packages).pack(pady=8)

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------
    def _set_busy(self, busy: bool):
        self.worker_running = busy
        state = "disabled" if busy else "normal"
        self.provision_btn.config(state=state)

    def _on_close(self):
        self.file_logger.close()
        self.destroy()


def _choose_from_list(parent, title: str, options: List[str]) -> Optional[str]:
    result = {"value": None}
    top = tk.Toplevel(parent)
    top.title(title)
    top.geometry("360x240")
    listbox = tk.Listbox(top)
    listbox.pack(fill="both", expand=True, padx=10, pady=10)
    for opt in options:
        listbox.insert("end", opt)

    def confirm():
        sel = listbox.curselection()
        if sel:
            result["value"] = options[sel[0]]
        top.destroy()

    ttk.Button(top, text="Select", command=confirm).pack(pady=6)
    parent.wait_window(top)
    return result["value"]


def main():
    app = ProvisionerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
