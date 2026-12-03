"""Pure review model, not an authorization engine or production executor."""
from dataclasses import dataclass, replace
import re

STEPS = (
    'STAGED', 'PREFLIGHT_PASS', 'MAINTENANCE_APPROVED', 'INGRESS_HELD',
    'CHECKPOINT_VERIFIED', 'MUTATION_ATTEMPTED', 'CHANGE_VERIFIED',
    'RESTRICTED_UAT_PASS', 'ADMISSION_APPROVED', 'ADMISSION_ATTEMPTED', 'LIVE_VERIFIED',
)


def pin(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) and value != '0'*64


@dataclass(frozen=True)
class Review:
    subject: str
    predecessor: str
    run_id: str
    stages: tuple = ()
    receipts: tuple = ()
    held: bool = False

    def __post_init__(self):
        if not (pin(self.subject) and pin(self.predecessor) and pin(self.run_id)):
            raise ValueError('invalid review identity')
        if (type(self.stages) is not tuple or type(self.receipts) is not tuple or
                self.stages != STEPS[:len(self.stages)] or len(self.stages) != len(self.receipts) or
                not all(pin(r) for r in self.receipts) or len(set(self.receipts)) != len(self.receipts) or
                type(self.held) is not bool):
            raise ValueError('invalid review history')

    def record(self, stage, receipt, subject, predecessor, run_id):
        if self.held or len(self.stages) == len(STEPS):
            raise ValueError('review closed; reconcile before any further action')
        if (subject, predecessor, run_id) != (self.subject, self.predecessor, self.run_id):
            raise ValueError('review identity mismatch')
        if stage != STEPS[len(self.stages)] or not pin(receipt) or receipt in self.receipts:
            raise ValueError('out of order or duplicate receipt')
        return replace(self, stages=self.stages + (stage,), receipts=self.receipts + (receipt,))

    def fail(self):
        return replace(self, held=True)

    def status(self):
        if 'ADMISSION_ATTEMPTED' in self.stages:
            recovery = 'HOLD_AND_RECONCILE_WRITES'
        elif 'MUTATION_ATTEMPTED' in self.stages:
            recovery = 'HOLD_AND_RECONCILE_MUTATION'
        elif 'INGRESS_HELD' in self.stages:
            recovery = 'REVIEW_UNCHANGED_TARGET_BEFORE_REOPEN'
        else:
            recovery = 'PRESERVE_CURRENT_TARGET_AND_INSPECT'
        return {'last_recorded_stage': self.stages[-1] if self.stages else 'PREPARED',
                'review_held': self.held, 'incident_policy': recovery,
                'automatic_rollback': False, 'deployment_authorized': False}
