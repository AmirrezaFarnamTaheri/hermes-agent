"""Crash barrier after real automation commit, before producer ACK/first claim."""
import runpy
import threading

from gateway.session_authority import SessionAuthority, admission_row

original = SessionAuthority._schedule


def schedule(self, ref):
    rows = [admission_row(record) for record in self.persistence.admissions.list(session_id=ref.session_id)]
    if any(r['principal_id'].startswith('automation:') for r in rows):
        # The parent kills this daemon after observing the committed admission.
        # Block before scheduling so the worker cannot claim it first, including on Windows.
        threading.Event().wait()
    original(self, ref)


SessionAuthority._schedule = schedule
runpy.run_module('gateway.run', run_name='__main__')
