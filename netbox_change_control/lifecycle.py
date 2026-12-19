"""
The status transitions of a change request.

Every move of `status` is made here. Each one locks the change request row, decides from the
status read under that lock, writes, records the step in the request's history, and then tells
the reviewers and the event rules. When the moves were spread across the model, the policy
module, a signal receiver and the views, one transition was announced twice and a stale one
could undo a merge; one home is what keeps each move decided once and announced once.

Two kinds of move:

- **Manual**: submit, return to draft, abandon, reopen. A person makes them, behind a permission.
- **Derived**: `refresh_status` recomputes Needs review, Approved or Rejected from the policy
  evaluation, `complete` records a merge, and `revert` undoes one. Signals call them, so no
  caller can forget.

Three steps change no status by themselves but are recorded here too, as the history is: a
merge that failed, a change window that closed on an automatic merge, and a change window that
moved.
"""

from django.db import transaction
from netbox.context import current_request

from netbox_change_control import events, policy
from netbox_change_control.choices import ChangeRequestStatusChoices, HistoryActionChoices

__all__ = (
    'abandon',
    'complete',
    'merge_failed_since_approval',
    'record_closed_window',
    'record_failed_merge',
    'record_window_change',
    'refresh_status',
    'reopen',
    'return_to_draft',
    'revert',
    'submit',
)

# The event each status announces on entry; Draft and Abandoned announce nothing.
STATUS_EVENTS = {
    ChangeRequestStatusChoices.NEEDS_REVIEW: events.CHANGE_REQUEST_REVIEW_REQUESTED,
    ChangeRequestStatusChoices.APPROVED: events.CHANGE_REQUEST_APPROVED,
    ChangeRequestStatusChoices.REJECTED: events.CHANGE_REQUEST_REJECTED,
    ChangeRequestStatusChoices.COMPLETED: events.CHANGE_REQUEST_COMPLETED,
}


def _announce(change_request, status, evaluation=None):
    """
    Tell the reviewers and the event rules that the request entered `status`.
    """
    from netbox_change_control.notifications import notify_status_change

    notify_status_change(change_request, status, evaluation)
    if event_type := STATUS_EVENTS.get(status):
        events.emit(change_request, event_type)


# The history entry each derived status records on entry.
STATUS_ACTIONS = {
    ChangeRequestStatusChoices.NEEDS_REVIEW: HistoryActionChoices.NEEDS_REVIEW,
    ChangeRequestStatusChoices.APPROVED: HistoryActionChoices.APPROVED,
    ChangeRequestStatusChoices.REJECTED: HistoryActionChoices.REJECTED,
}


def _move(change_request, status):
    change_request.snapshot()
    change_request.status = status
    change_request.save(update_fields=['status'])
    # The cached columns the list reads depend on the status, so every move refreshes them.
    policy.refresh_cached_state(change_request)


def _record(change_request, action, user=None, reviewers=()):
    """
    Add a step to the request's history, by `user` or else by the user of the current request.
    """
    from netbox_change_control.models import HistoryEntry

    if user is None:
        request_user = getattr(current_request.get(), 'user', None)
        user = request_user if request_user is not None and request_user.is_authenticated else None
    entry = HistoryEntry.objects.create(change_request=change_request, action=action, user=user)
    if reviewers:
        entry.reviewers.set(reviewers)
    return entry


def _keep_merged_changes(change_request, merge):
    """
    Copy what the merge put into main from the branch diff, which the branch takes with it when
    it is deleted.
    """
    from netbox_branching.models import ChangeDiff

    from netbox_change_control.models import MergedChange

    MergedChange.objects.bulk_create(
        MergedChange(
            merge=merge,
            object_type_id=diff.object_type_id,
            object_id=diff.object_id,
            object_repr=diff.object_repr,
            action=diff.action,
            original=diff.original,
            modified=diff.modified,
        )
        for diff in ChangeDiff.objects.filter(branch_id=change_request.branch_id)
    )


def submit(change_request):
    """
    Put a draft into review, matching its policies. Returns True if the status moved.

    The status is set here rather than left to `refresh_status`, because that treats draft as
    the author's to hold and will not move a request out of it on its own. The announcement is
    made here for the same reason: by the time the refresh runs the status is already Needs
    review, so it sees no transition, and submitting without telling anybody is the one outcome
    that makes the whole thing pointless.
    """
    from netbox_change_control.batching import batched, schedule_refresh

    with transaction.atomic():
        if not change_request.lock_status() or not change_request.can_be_submitted:
            return False

        _move(change_request, ChangeRequestStatusChoices.NEEDS_REVIEW)
        _record(change_request, HistoryActionChoices.SUBMITTED)
        with batched():
            policy.sync_policies(change_request)
            schedule_refresh(change_request)

        # The refresh may have carried it further, to Approved on a policy needing no human or
        # to Rejected on a standing rejection, and it announces those itself.
        change_request.refresh_from_db()
        if change_request.status == ChangeRequestStatusChoices.NEEDS_REVIEW:
            _announce(change_request, ChangeRequestStatusChoices.NEEDS_REVIEW)

        # Distinct from review requested, which also fires when a later edit invalidates an
        # approval: this one is the author's deliberate act of asking for review.
        events.emit(change_request, events.CHANGE_REQUEST_SUBMITTED)
    return True


def return_to_draft(change_request):
    """
    Pull a submitted request back out of review. Returns True if the status moved.

    The reviews are kept. They may already be stale, and if they are not they still stand: a
    reviewer's position on the change does not stop being their position because the author
    wants to work on it some more. What stops is the merge, because a draft is not approved and
    the gate reads the status.
    """
    with transaction.atomic():
        if not change_request.lock_status() or not change_request.can_return_to_draft:
            return False
        _move(change_request, ChangeRequestStatusChoices.DRAFT)
        _record(change_request, HistoryActionChoices.RETURNED_TO_DRAFT)
    return True


def abandon(change_request):
    """
    Give up on a change request. Returns True if the status moved.
    """
    with transaction.atomic():
        if not change_request.lock_status() or not change_request.can_be_abandoned:
            return False
        _move(change_request, ChangeRequestStatusChoices.ABANDONED)
        _record(change_request, HistoryActionChoices.ABANDONED)
    return True


def reopen(change_request):
    """
    Bring an abandoned request back, then let the evaluation decide where it lands.

    It returns to Draft rather than to whatever it held before, because the reviews it carried
    may since have gone stale and the policies may since have changed. Submitting it again
    matches the policies and computes the honest answer instead of restoring a remembered one.
    """
    with transaction.atomic():
        if not change_request.lock_status() or not change_request.can_be_reopened:
            return False
        _move(change_request, ChangeRequestStatusChoices.DRAFT)
        _record(change_request, HistoryActionChoices.REOPENED)
        refresh_status(change_request)
    return True


def complete(change_request, user=None):
    """
    Record that `user` merged the branch. Returns True if the status moved.
    """
    with transaction.atomic():
        if not change_request.lock_status() or not change_request.can_be_completed:
            return False
        _move(change_request, ChangeRequestStatusChoices.COMPLETED)
        _keep_merged_changes(change_request, _record(change_request, HistoryActionChoices.MERGED, user))
        _announce(change_request, ChangeRequestStatusChoices.COMPLETED)
    return True


def revert(change_request, user=None):
    """
    Record that `user` reverted the branch, and return a completed request to Draft. Returns
    True if the status moved.

    The revert is recorded whatever the status, because its time is what makes the reviews
    stale. The author then submits the request again and the reviewers decide again, as after
    a reopen.
    """
    from netbox_change_control.notifications import notify_revert

    with transaction.atomic():
        if not change_request.lock_status():
            return False
        _record(change_request, HistoryActionChoices.REVERTED, user)
        if not change_request.can_be_reverted:
            return False
        _move(change_request, ChangeRequestStatusChoices.DRAFT)
        refresh_status(change_request)
        notify_revert(change_request)
        events.emit(change_request, events.CHANGE_REQUEST_REVERTED)
    return True


def record_failed_merge(change_request, user=None):
    """
    Record that `user`'s merge of the branch failed. The status stays, so the merge can be tried
    again once its cause is fixed.
    """
    _record(change_request, HistoryActionChoices.MERGE_FAILED, user)


def merge_failed_since_approval(change_request):
    """
    Whether a merge has failed since the request was last approved.

    An automatic merge stops there: the same merge would fail again at every sweep. Approving
    the request again is the decision to try again; a person can still merge it by hand.
    """
    last = (
        change_request.history.filter(action__in=(HistoryActionChoices.APPROVED, HistoryActionChoices.MERGE_FAILED))
        .order_by('-time', '-pk')
        .values_list('action', flat=True)
        .first()
    )
    return last == HistoryActionChoices.MERGE_FAILED


def record_closed_window(change_request):
    """
    Record that the change window closed before the automatic merge, and tell the requester.
    Returns True if it was recorded.

    Once per window: a step recorded after the window closed covers it, and moving the window
    later makes the next close a new one.
    """
    from netbox_change_control.automerge import AutoMergeStop, stopped
    from netbox_change_control.notifications import notify_window_closed

    with transaction.atomic():
        if not change_request.lock_status():
            return False
        # The caller read the request before the lock: it may have merged, or its window moved.
        change_request.refresh_from_db(fields=['auto_merge', 'scheduled_start', 'scheduled_end'])
        if stopped(change_request) != AutoMergeStop.WINDOW_CLOSED:
            return False
        if change_request.history.filter(
            action=HistoryActionChoices.WINDOW_CLOSED, time__gte=change_request.scheduled_end
        ).exists():
            return False
        _record(change_request, HistoryActionChoices.WINDOW_CLOSED)
        notify_window_closed(change_request)
        events.emit(change_request, events.CHANGE_REQUEST_WINDOW_CLOSED)
    return True


def record_window_change(change_request):
    """
    Record that the change window moved, which makes the reviews given before it stale: they
    approved the old slot as well as the content.
    """
    with transaction.atomic():
        if not change_request.lock_status():
            return False
        _record(change_request, HistoryActionChoices.WINDOW_CHANGED)
        refresh_status(change_request)
    return True


def refresh_status(change_request, run_checks_on_approval=True):
    """
    Recompute a change request's status from its current policy evaluation.

    `status` is a cached view of the evaluation, so it must be refreshed on every path that can
    change the outcome: a review added, edited or removed, or a policy attached or detached.
    Signal receivers call this so no caller can forget.

    Two statuses are the author's to hold rather than the evaluation's to compute, and are left
    alone here. Terminal statuses are never reopened. Draft means "not submitted", so a request
    the author has pulled back must stay pulled back even while reviews arrive and policies move
    around it; without this, the first signal after a withdrawal would push it straight back
    into review. Submitting is what leaves draft, and it says so explicitly.

    `run_checks_on_approval` exists for the one caller which runs the checks itself immediately
    afterwards. Reaching Approved normally has to refresh them here, but a caller that is about
    to do it anyway would otherwise put the whole suite through twice.
    """
    with transaction.atomic():
        if not change_request.lock_status():
            return change_request.status
        return _refresh_locked_status(change_request, run_checks_on_approval)


def _refresh_locked_status(change_request, run_checks_on_approval):
    if change_request.status in ChangeRequestStatusChoices.TERMINAL:
        return change_request.status

    if change_request.status == ChangeRequestStatusChoices.DRAFT:
        # The cached columns still have to follow the branch: a draft can gain a conflict.
        policy.refresh_cached_state(change_request)
        return change_request.status

    evaluation = policy.evaluate_change_request(change_request)
    if evaluation.rejections:
        status = ChangeRequestStatusChoices.REJECTED
    elif evaluation.satisfied:
        status = ChangeRequestStatusChoices.APPROVED
    else:
        status = ChangeRequestStatusChoices.NEEDS_REVIEW

    if status != change_request.status:
        _move(change_request, status)
        _record(change_request, STATUS_ACTIONS[status], reviewers=_deciding_reviewers(status, evaluation))
        # Announced only on an actual transition, so a busy request does not spam reviewers or
        # fire a webhook per save.
        _announce(change_request, status, evaluation)

        if status == ChangeRequestStatusChoices.APPROVED and run_checks_on_approval:
            # Reaching Approved is the moment a merge becomes possible, so refresh the checks
            # here. A branch edit invalidates the reviews but not the stored check results, so
            # without this a request could be edited to introduce a conflict, re-approved, and
            # then merged against a stale "no conflicts" row. run_checks also attempts the
            # automatic merge and refreshes the cached columns, so neither is repeated here.
            from netbox_change_control.checks import run_checks

            run_checks(change_request)
            return status

    # Last, so it reads the settled status.
    policy.refresh_cached_state(change_request)
    return status


def _deciding_reviewers(status, evaluation):
    """
    The reviewers whose reviews decided `status`: the approvals that counted, or the rejections.
    """
    if status == ChangeRequestStatusChoices.APPROVED:
        return {approval.reviewer for rule in evaluation.rules for approval in rule.approvals}
    if status == ChangeRequestStatusChoices.REJECTED:
        return {rejection.reviewer for rejection in evaluation.rejections}
    return set()
