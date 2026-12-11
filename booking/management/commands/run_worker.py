import logging
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from booking.outbox import expire_holds, process_outbox

log = logging.getLogger("tickethold.worker")


class Command(BaseCommand):
    help = "Deliver outbox events and expire lapsed holds. Safe to run several copies."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=1.0, help="Seconds to sleep when idle")
        parser.add_argument("--once", action="store_true", help="Run one pass and exit")

    def handle(self, *args, **opts):
        self.running = True
        signal.signal(signal.SIGTERM, self._stop)
        signal.signal(signal.SIGINT, self._stop)
        log.info("worker_started")
        while self.running:
            close_old_connections()
            try:
                busy = process_outbox() + expire_holds()
            except Exception:  # keep the loop alive; the next pass retries
                log.exception("worker_pass_failed")
                busy = 0
            if opts["once"]:
                break
            if not busy:
                time.sleep(opts["interval"])
        log.info("worker_stopped")

    def _stop(self, *_):
        # Finish the current batch, then exit: no half-processed rows.
        self.running = False
