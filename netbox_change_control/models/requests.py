from core.choices import ObjectChangeActionChoices
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from netbox.models import NetBoxModel, PrimaryModel
from utilities.exceptions import AbortRequest

from netbox_change_control.choices import (
    ChangeRequestPriorityChoices,
    ChangeRequestStatusChoices,
    ChangesSource,
    ChangeWindowState,
    HistoryActionChoices,
    ReviewDecisionChoices,
)

__all__ = (
    'ChangeRequest',
    'ChangeRequestPolicy',
    'HistoryEntry',
    'MergedChange',
    'Review',
)


class ChangeRequest(PrimaryModel):
    """
    A proposal to merge one branch, together with the policies which govern it and the
    reviews submitted against it.
    """

    branch = models.OneToOneField(
        to='netbox_branching.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='change_request',
        verbose_name=_('branch'),
        help_text=_('Cleared if the branch is deleted. The record of the change survives.'),
    )
    branch_name = models.CharField(
        verbose_name=_('branch name'),
        max_length=100,
        blank=True,
        editable=False,
        help_text=_('Name of the branch, kept so the record stays readable after the branch is gone.'),
    )
    ref = models.CharField(
        verbose_name=_('reference'),
        max_length=100,
        blank=True,
        db_index=True,
        help_text=_('External reference: a ticket id, a change number, whatever your process uses.'),
    )
    title = models.CharField(
        verbose_name=_('title'),
        max_length=200,
    )
    status = models.CharField(
        verbose_name=_('status'),
        max_length=32,
        choices=ChangeRequestStatusChoices,
        default=ChangeRequestStatusChoices.DRAFT,
    )
    priority = models.CharField(
        verbose_name=_('priority'),
        max_length=32,
        choices=ChangeRequestPriorityChoices,
        default=ChangeRequestPriorityChoices.MEDIUM,
    )
    requester = models.ForeignKey(
        to='users.User',
        on_delete=models.PROTECT,
        related_name='change_requests',
        verbose_name=_('requester'),
    )
    scheduled_start = models.DateTimeField(
        verbose_name=_('window opens'),
        null=True,
        blank=True,
        help_text=_('Earliest time this change may be merged. Leave empty for no restriction.'),
    )
    scheduled_end = models.DateTimeField(
        verbose_name=_('window closes'),
        null=True,
        blank=True,
        help_text=_('Latest time this change may be merged. Leave empty for no restriction.'),
    )
    auto_merge = models.BooleanField(
        verbose_name=_('merge automatically'),
        default=False,
        help_text=_(
            'Merge as soon as the change is approved, every required check passes, and the change window is open.'
        ),
    )
    # Two cached views of the branch, kept so the change request list can show them without
    # asking the database per row.
    #
    # This is the same split the plugin already makes for `status`: a cache for display and
    # filtering, never for a decision. The merge gate recomputes, and so does the change
    # request page. Nothing that permits a merge reads these.
    cached_conflicted = models.BooleanField(
        verbose_name=_('conflicts with main'),
        default=False,
        editable=False,
        help_text=_('Whether the branch genuinely conflicts with main, as of the last refresh.'),
    )
    cached_gates_cleared = models.BooleanField(
        verbose_name=_('gates cleared'),
        default=False,
        editable=False,
        help_text=_('Whether the policies and the required checks were satisfied at the last refresh.'),
    )
    policies = models.ManyToManyField(
        to='netbox_change_control.Policy',
        through='netbox_change_control.ChangeRequestPolicy',
        related_name='change_requests',
        blank=True,
        verbose_name=_('policies'),
    )

    # What the request says about the change. Frozen once the request is finished.
    RECORD_FIELDS = ('ref', 'title', 'description', 'priority', 'scheduled_start', 'scheduled_end', 'auto_merge')
    WINDOW_FIELDS = ('scheduled_start', 'scheduled_end')

    class Meta:
        ordering = ('-created',)
        # Each codename is the action alone; see Policy.Meta.permissions.
        permissions = (
            ('override_window', 'Can merge a change request outside its change window'),
            # Status is derived from the policy evaluation, so it is not an editable field.
            # The two transitions a person legitimately makes by hand get an action each,
            # rather than leaving the field writable and hoping nobody sets it to completed.
            ('abandon', 'Can abandon a change request'),
            ('reopen', 'Can reopen an abandoned change request'),
        )
        verbose_name = _('change request')
        verbose_name_plural = _('change requests')

    def __str__(self):
        return f'CR{self.pk}: {self.title}'

    @classmethod
    def from_db(cls, db, field_names, values, **kwargs):
        """
        Remember the values this row was loaded with, so `clean()` can refuse a move to another
        branch, or an edit of a finished request. `**kwargs` carries the arguments Django adds
        between releases.
        """
        instance = super().from_db(db, field_names, values, **kwargs)
        instance._loaded_values = {name: instance.__dict__.get(name) for name in ('branch_id', *cls.RECORD_FIELDS)}
        return instance

    def save(self, *args, **kwargs):
        # Keep the denormalised name in step while the branch exists, so it is still correct
        # after a rename and still present after a delete.
        if self.branch_id and self.branch:
            self.branch_name = self.branch.name
            if (update_fields := kwargs.get('update_fields')) is not None:
                kwargs['update_fields'] = {*update_fields, 'branch_name'}
        # The edit form shows the window to the second, so a finer value would read as a move of
        # the window, which makes the reviews stale, the next time the form saves another field.
        for name in self.WINDOW_FIELDS:
            if value := getattr(self, name):
                setattr(self, name, value.replace(microsecond=0))
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('plugins:netbox_change_control:changerequest', args=[self.pk])

    @property
    def branch_label(self):
        """
        The branch to show. Falls back to the stored name once the branch is deleted.
        """
        if self.branch_id and self.branch:
            return self.branch.name
        return self.branch_name or _('(deleted branch)')

    def clean(self):
        super().clean()
        if self.auto_merge and self.requester_id and not self.requester_can_merge:
            raise ValidationError(
                {
                    'auto_merge': _(
                        '%(requester)s, who opened this change request, cannot merge this branch, and an automatic '
                        'merge runs as them.'
                    )
                    % {'requester': self.requester}
                }
            )
        if self.is_open and not self.branch_id:
            raise ValidationError({'branch': _('An open change request needs a branch.')})
        if self.scheduled_start and self.scheduled_end:
            if self.scheduled_end <= self.scheduled_start:
                raise ValidationError(
                    {
                        'scheduled_end': _('The window must close after it opens.'),
                    }
                )
        loaded = getattr(self, '_loaded_values', None)
        if self._state.adding or loaded is None:
            return
        # The reviews, the policies and the checks all describe the branch the request was opened
        # for, so moving the request would carry them over to changes nobody reviewed.
        if self.branch_id != loaded['branch_id']:
            raise ValidationError(
                {'branch': _('A change request stays on its branch. Open a new change request for another branch.')}
            )
        # A finished request is the record of a decision; its tags and comments stay open for notes.
        if self.status in ChangeRequestStatusChoices.TERMINAL:
            if changed := [name for name in self.RECORD_FIELDS if getattr(self, name) != loaded[name]]:
                message = _('This change request is %(status)s, so it is kept as it was.') % {
                    'status': self.get_status_display().lower()
                }
                raise ValidationError(dict.fromkeys(changed, message))

    @property
    def has_window(self):
        return bool(self.scheduled_start or self.scheduled_end)

    def window_state(self):
        """
        Return the ChangeWindowState the clock is in now.

        A window with only one bound is half-open: a start alone means "not before", an end
        alone means "not after".
        """
        if not self.has_window:
            return ChangeWindowState.NONE
        now = timezone.now()
        if self.scheduled_start and now < self.scheduled_start:
            return ChangeWindowState.EARLY
        if self.scheduled_end and now > self.scheduled_end:
            return ChangeWindowState.CLOSED
        return ChangeWindowState.OPEN

    @property
    def window_is_open(self):
        return self.window_state() in (ChangeWindowState.NONE, ChangeWindowState.OPEN)

    @property
    def auto_merge_window_warning(self):
        """
        Report a change window too short for automatic merging to be relied on, else None.

        See netbox_change_control.automerge.unreliable_window for why a short window is a
        trap: the sweep which merges a request waiting on its window runs on a fixed
        interval, and can step over a window shorter than that interval.
        """
        from netbox_change_control.automerge import unreliable_window

        return unreliable_window(self)

    @property
    def auto_merge_stopped(self):
        """
        The AutoMergeStop that holds this approved request back, else None.
        """
        from netbox_change_control.automerge import stopped

        return stopped(self)

    @property
    def requester_can_merge(self):
        """
        Whether the requester may merge this request's branch, which an automatic merge needs.

        A request with no branch yet, or whose branch is gone, has nothing to check against.
        """
        from netbox_change_control.permissions import MERGE_PERMISSION

        if not self.branch_id:
            return True
        return self.requester.has_perm(MERGE_PERMISSION, self.branch)

    @property
    def auto_merge_blocked(self):
        """
        True when this open request asks to merge itself but its requester may not merge the branch.
        """
        from netbox.plugins import get_plugin_config

        if not (self.is_open and self.auto_merge and get_plugin_config('netbox_change_control', 'enable_auto_merge')):
            return False
        return not self.requester_can_merge

    @property
    def branch_deleted(self):
        """
        True when the branch this request reviewed no longer exists.

        Such a request is a historical record only: it cannot be merged, its diff is gone,
        and its checks no longer have anything to inspect.
        """
        return self.branch_id is None

    def get_status_color(self):
        return ChangeRequestStatusChoices.colors.get(self.status)

    def get_priority_color(self):
        return ChangeRequestPriorityChoices.colors.get(self.priority)

    @property
    def is_approved(self):
        """
        The people gate: the policies are satisfied.

        This is not the same as being mergeable. Checks and the change window are separate
        gates, so an approved request can still be blocked. Use `is_ready_to_merge` to ask
        whether the change can actually go ahead.
        """
        return self.status == ChangeRequestStatusChoices.APPROVED

    @property
    def conflicts(self):
        """
        Return the branch diffs which conflict with main, evaluated now.
        """
        from netbox_branching.models import ChangeDiff

        if self.branch_deleted:
            return []
        return list(
            ChangeDiff.objects.filter(branch=self.branch, conflicts__isnull=False).select_related('object_type')
        )

    @property
    def has_conflicts(self):
        """
        The cached answer, so a list of change requests costs no queries for this column.

        Use `conflicts` where the actual objects are wanted, which is a single change request's
        own page.
        """
        return self.cached_conflicted

    @property
    def merge_indicator(self):
        """
        The authoritative answer to "can this merge right now", or None if there is no branch.

        Delegates to netbox-branching, so it accounts for every gate: our policies, checks
        and window, plus any validator another plugin has registered. The gates say nothing about
        the branch itself, and netbox-branching merges only a ready one.
        """
        from netbox_branching.utilities import BranchActionIndicator

        if self.branch_deleted:
            return None
        indicator = self.branch.can_merge
        if indicator.permitted and not self.branch.ready:
            return BranchActionIndicator(
                False,
                _('The branch is not ready to merge (status: %(status)s).')
                % {'status': self.branch.get_status_display()},
            )
        return indicator

    @property
    def is_ready_to_merge(self):
        """
        The authoritative answer, recomputed now. Used by the change request page and the API.
        """
        indicator = self.merge_indicator
        return bool(indicator and indicator.permitted)

    @property
    def cached_ready_to_merge(self):
        """
        The cheap answer, for a list of change requests. No queries at all.

        `cached_gates_cleared` covers the policies and the required checks, which only change
        when something happens and so can be cached on that event. The change window is the
        one gate that turns on the clock alone, with no event to hang a refresh on, so it is
        evaluated here from two fields already loaded on the row. netbox-branching sends no
        signal for most moves of a branch's status, so that is read here as well.

        It does not account for merge validators registered by other plugins, which
        `is_ready_to_merge` does. The change request page is the authoritative answer, and the
        merge gate itself never reads this.
        """
        return self.cached_gates_cleared and self.window_is_open and self.branch.ready

    @property
    def merge_blocked_reason(self):
        """
        Why the merge is blocked, or an empty string when it is not.
        """
        if self.branch_deleted:
            return str(_('The branch has been deleted.'))
        indicator = self.merge_indicator
        if indicator.permitted:
            return ''
        return indicator.message

    def lock_status(self):
        """
        Lock this row until the transaction ends and read its status again. Returns False if
        the row is gone. Call it inside `transaction.atomic()`.

        Every status transition decides from the current status, so two requests holding the
        same old status could otherwise both make the move: both announce it, or one undo the
        other, such as an abandon landing on a request that has just merged.
        """
        # NO KEY UPDATE, the lock the status write takes anyway: a plain FOR UPDATE would also
        # stop every transaction adding a review, a check or a comment here from committing.
        status = (
            type(self)
            .objects.select_for_update(no_key=True)
            .filter(pk=self.pk)
            .values_list('status', flat=True)
            .first()
        )
        if status is None:
            return False
        self.status = status
        return True

    @property
    def is_open(self):
        return self.status in ChangeRequestStatusChoices.OPEN

    @property
    def review_refusal(self):
        """
        Why this request takes no new or edited review, or None while it is open.
        """
        if self.is_open:
            return None
        return _('This change request is %(status)s, so it can no longer be reviewed.') % {
            'status': self.get_status_display().lower()
        }

    @property
    def policies_follow_branch(self):
        """
        Whether the attached policies are kept matched to what the branch touches.

        Only while the request is under review: submitting matches them, and from then on every
        change to the branch or to a policy re-matches them. A draft is not evaluated, so it has
        nothing to match yet, and a finished request or one without a branch keeps the policies
        that governed it as part of its record.
        """
        return self.status in ChangeRequestStatusChoices.UNDER_REVIEW and not self.branch_deleted

    @property
    def can_be_submitted(self):
        """
        A draft is the only thing there is to submit.
        """
        return self.status == ChangeRequestStatusChoices.DRAFT

    @property
    def can_return_to_draft(self):
        """
        Anything open and already submitted can be pulled back.

        Including an approved one: an author who spots a problem after approval should be able
        to take the change off the table rather than race the merge, and pulling it back is
        the reversible way to do that. Abandoning is the one-way door.
        """
        return self.is_open and self.status != ChangeRequestStatusChoices.DRAFT

    def submit(self):
        """
        Put a draft into review, matching its policies. Returns True if the status moved.
        """
        from netbox_change_control import lifecycle

        return lifecycle.submit(self)

    def return_to_draft(self):
        """
        Pull a submitted request back out of review. Returns True if the status moved.
        """
        from netbox_change_control import lifecycle

        return lifecycle.return_to_draft(self)

    @property
    def can_be_abandoned(self):
        """
        An open request can be given up on. A finished one cannot: abandoning a merged change
        would claim it never happened.
        """
        return self.status in ChangeRequestStatusChoices.OPEN

    @property
    def can_be_reopened(self):
        """
        Only an abandoned request comes back, and only while its branch exists.

        Completed is the record of a merge that actually happened, so reopening it would
        invite a second merge of a branch that is already in main. A request without a branch
        has nothing left to merge, which is why deleting the branch abandoned it.
        """
        return self.status == ChangeRequestStatusChoices.ABANDONED and not self.branch_deleted

    @property
    def is_completed(self):
        return self.status == ChangeRequestStatusChoices.COMPLETED

    @property
    def can_be_completed(self):
        """
        A merge completes a request whatever its status, except one already completed.

        With the merge gate on, only an approved request can merge. With it off, any branch can,
        and the record must still say that the change went into main.
        """
        return not self.is_completed

    @property
    def can_be_reverted(self):
        """
        Only a completed request has a merge to undo.
        """
        return self.is_completed

    def abandon(self):
        """
        Give up on this change request. Returns True if the status moved.
        """
        from netbox_change_control import lifecycle

        return lifecycle.abandon(self)

    def reopen(self):
        """
        Bring an abandoned request back as a draft. Returns True if the status moved.
        """
        from netbox_change_control import lifecycle

        return lifecycle.reopen(self)

    @property
    def last_merge(self):
        """
        The history entry of the last merge that kept its changes, or None.
        """
        return (
            self.history.filter(action=HistoryActionChoices.MERGED, merged_changes__isnull=False)
            .distinct()
            .order_by('-time', '-pk')
            .first()
        )

    @property
    def changes_source(self):
        """
        Where the changes are read from: the branch while it exists and the change can still
        move, else the record of the last merge.
        """
        if not self.branch_deleted and not self.is_completed:
            return ChangesSource.BRANCH
        return ChangesSource.MERGE if self.last_merge is not None else ChangesSource.NONE

    def changes(self):
        """
        The changed objects, from `changes_source`: ChangeDiff rows or MergedChange rows, which
        offer the same fields.
        """
        from netbox_branching.models import ChangeDiff

        source = self.changes_source
        if source == ChangesSource.BRANCH:
            return list(ChangeDiff.objects.filter(branch=self.branch).select_related('object_type'))
        if source == ChangesSource.MERGE:
            return list(self.last_merge.merged_changes.select_related('object_type'))
        return []

    def evaluate(self):
        """
        Return a PolicyEvaluation describing which rules are satisfied.
        """
        from netbox_change_control.policy import evaluate_change_request

        return evaluate_change_request(self)


class ChangeRequestPolicy(models.Model):
    """
    Through table binding a policy to a change request.

    `matched_object_types` records which object types in the branch caused the policy to
    attach, which is what the change request page shows beside each policy.

    There is no "attached by hand" state. Which policies govern a change is decided from the
    objects its branch touches, and nothing else can attach one, which is the whole point:
    an author who could choose would choose the weakest.
    """

    change_request = models.ForeignKey(
        to=ChangeRequest,
        on_delete=models.CASCADE,
        related_name='policy_bindings',
    )
    policy = models.ForeignKey(
        to='netbox_change_control.Policy',
        on_delete=models.PROTECT,
        related_name='policy_bindings',
    )
    matched_object_types = models.JSONField(
        verbose_name=_('matched object types'),
        default=list,
        blank=True,
        help_text=_('The object types in the branch which caused this policy to attach.'),
    )

    class Meta:
        ordering = ('policy__weight', 'policy__name')
        constraints = (
            models.UniqueConstraint(
                fields=('change_request', 'policy'),
                name='%(app_label)s_%(class)s_unique_request_policy',
            ),
        )
        # Django creates four permissions for every model. No view of this plugin reads any of
        # these, and granting one was a trap: an administrator reaching for
        # delete_changerequestpolicy to detach a policy by hand gets it back at the next
        # re-match. Restore them if this table ever grows a view.
        default_permissions = ()
        verbose_name = _('change request policy')
        verbose_name_plural = _('change request policies')

    def __str__(self):
        return f'{self.change_request} / {self.policy}'


class HistoryEntry(models.Model):
    """
    One step in the life of a change request: who did it, when, and which reviews counted.

    The changelog cannot hold this: a merge and its status change run in a background job with
    no request, so NetBox records nothing, and a reviewer's new decision replaces their previous
    review. netbox-branching's branch events are deleted with the branch, and the change request
    is kept as the record of the decision.
    """

    change_request = models.ForeignKey(
        to=ChangeRequest,
        on_delete=models.CASCADE,
        related_name='history',
        verbose_name=_('change request'),
    )
    action = models.CharField(
        verbose_name=_('action'),
        max_length=30,
        choices=HistoryActionChoices,
        editable=False,
    )
    user = models.ForeignKey(
        to='users.User',
        on_delete=models.PROTECT,
        related_name='+',
        null=True,
        blank=True,
        editable=False,
        verbose_name=_('user'),
    )
    reviewers = models.ManyToManyField(
        to='users.User',
        related_name='+',
        blank=True,
        editable=False,
        verbose_name=_('reviewers'),
        help_text=_('The approvals that counted for Approved, or the rejections for Rejected.'),
    )
    time = models.DateTimeField(
        verbose_name=_('time'),
        default=timezone.now,
        editable=False,
    )

    class Meta:
        ordering = ('time', 'pk')
        # Written by the lifecycle only; nothing grants a write to them.
        default_permissions = ()
        verbose_name = _('history entry')
        verbose_name_plural = _('history entries')

    def __str__(self):
        return f'{self.change_request} / {self.get_action_display()}'

    def get_action_color(self):
        return HistoryActionChoices.colors.get(self.action)


class MergedChange(models.Model):
    """
    One object as a merge put it into main: the record of the change, kept after the branch.

    Copied from the branch diff when the merge is recorded, and never written again. It offers
    the fields of a ChangeDiff, so the Changes tab renders either.
    """

    merge = models.ForeignKey(
        to=HistoryEntry,
        on_delete=models.CASCADE,
        related_name='merged_changes',
        editable=False,
        verbose_name=_('merge'),
    )
    object_type = models.ForeignKey(
        to='contenttypes.ContentType',
        on_delete=models.PROTECT,
        related_name='+',
        editable=False,
        verbose_name=_('object type'),
    )
    object_id = models.PositiveBigIntegerField(verbose_name=_('object ID'), editable=False)
    object_repr = models.CharField(verbose_name=_('object'), max_length=200, editable=False)
    action = models.CharField(
        verbose_name=_('action'), max_length=50, choices=ObjectChangeActionChoices, editable=False
    )
    original = models.JSONField(verbose_name=_('before'), blank=True, null=True, editable=False)
    modified = models.JSONField(verbose_name=_('after'), blank=True, null=True, editable=False)

    # A merge is done, so nothing is left in conflict.
    conflicts = None

    class Meta:
        # The order of the branch diff it was copied from.
        ordering = ('pk',)
        # Written by the lifecycle only; nothing grants a write to them.
        default_permissions = ()
        verbose_name = _('merged change')
        verbose_name_plural = _('merged changes')

    def __str__(self):
        return f'{self.get_action_display()} {self.object_repr}'

    def get_action_color(self):
        return ObjectChangeActionChoices.colors.get(self.action)


class Review(NetBoxModel):
    """
    One reviewer's decision on a change request. A reviewer holds at most one review per
    change request; submitting again replaces the previous decision.
    """

    change_request = models.ForeignKey(
        to=ChangeRequest,
        on_delete=models.CASCADE,
        related_name='reviews',
        verbose_name=_('change request'),
    )
    reviewer = models.ForeignKey(
        to='users.User',
        on_delete=models.PROTECT,
        related_name='change_control_reviews',
        verbose_name=_('reviewer'),
    )
    decision = models.CharField(
        verbose_name=_('decision'),
        max_length=32,
        choices=ReviewDecisionChoices,
    )
    comment = models.TextField(
        verbose_name=_('comment'),
        blank=True,
    )
    branch_change_time = models.DateTimeField(
        verbose_name=_('branch state at review'),
        null=True,
        blank=True,
        editable=False,
        help_text=_('Timestamp of the most recent branch change when this review was submitted.'),
    )

    # The branch state the reviewer read the changes at, set by a form whose review restates a
    # position; None for a caller which showed no page, such as the REST API.
    seen_change_time = None

    class Meta:
        ordering = ('-created',)
        constraints = (
            models.UniqueConstraint(
                fields=('change_request', 'reviewer'),
                name='%(app_label)s_%(class)s_unique_request_reviewer',
            ),
        )
        verbose_name = _('review')
        verbose_name_plural = _('reviews')

    def __str__(self):
        return f'{self.reviewer} {self.get_decision_display()} {self.change_request}'

    def get_absolute_url(self):
        return reverse('plugins:netbox_change_control:changerequest', args=[self.change_request_id])

    def get_decision_color(self):
        return ReviewDecisionChoices.colors.get(self.decision)

    @classmethod
    def from_db(cls, db, field_names, values, **kwargs):
        """
        Remember the decision this row was loaded with, so `save()` can tell a reviewer
        restating their position from an incidental write.

        `**kwargs` is not decoration: Django adds keyword arguments to this signature between
        releases and passes them positionally to nobody, so an override which lists the
        arguments it knows breaks every read of the model on the next upgrade. Django 6.1
        added `fetch_mode` and did exactly that. NetBox's own overrides take `**kwargs` for
        the same reason.
        """
        instance = super().from_db(db, field_names, values, **kwargs)
        instance._loaded_decision = instance.decision
        return instance

    def save(self, *args, refresh_snapshot=None, **kwargs):
        """
        Record which branch state this review was made against.

        The snapshot must refresh only when the reviewer actually restates their position:
        on creation, when the decision changes, or when a caller says so explicitly by
        passing `refresh_snapshot=True` (what the review form does).

        It must NOT refresh on an incidental save. Correcting a typo in the comment, a bulk
        edit, or an API PATCH of an unrelated field would otherwise silently revalidate a
        stale approval against branch content the reviewer never saw.
        """
        from netbox_change_control.policy import review_snapshot_time

        if refresh_snapshot is None:
            refresh_snapshot = self._state.adding or getattr(self, '_loaded_decision', self.decision) != self.decision

        if refresh_snapshot and self.change_request_id:
            snapshot = review_snapshot_time(self.change_request.branch)
            if snapshot is not None and self.seen_change_time is not None:
                # The earlier one: a change saved since the validation stays uncovered, and a
                # posted time in the future covers nothing more.
                snapshot = min(snapshot, self.seen_change_time)
            self.branch_change_time = snapshot
            if 'update_fields' in kwargs and kwargs['update_fields'] is not None:
                kwargs['update_fields'] = {*kwargs['update_fields'], 'branch_change_time'}

        with transaction.atomic():
            # clean() read the status without the lock, so the request may have finished since.
            if self.change_request_id and self.change_request.lock_status():
                if refusal := self.change_request.review_refusal:
                    raise AbortRequest(refusal)
            super().save(*args, **kwargs)
        self._loaded_decision = self.decision

    @property
    def is_stale(self):
        """
        True when the branch has changed since this review was submitted.

        A stale approval must not count toward a policy rule, otherwise a reviewer's sign-off
        silently covers work they never saw.
        """
        from netbox_change_control.policy import last_change_time, review_is_stale

        if self.branch_change_time is None:
            return False
        return review_is_stale(self, last_change_time(self.change_request.branch))

    def clean(self):
        from netbox_change_control.policy import last_change_time

        super().clean()
        if self.change_request_id and (refusal := self.change_request.review_refusal):
            raise ValidationError(refusal)
        if self.decision == ReviewDecisionChoices.REJECT and not self.comment:
            raise ValidationError({'comment': _('A comment is required when requesting changes.')})
        if self.change_request_id and self.reviewer_id:
            if self.change_request.requester_id == self.reviewer_id:
                raise ValidationError({'reviewer': _('A user cannot review their own change request.')})
        if self.change_request_id and self.seen_change_time is not None:
            latest_change = last_change_time(self.change_request.branch)
            if latest_change is not None and latest_change > self.seen_change_time:
                raise ValidationError(
                    _(
                        'The branch or the change window changed after the state that you reviewed, so your review '
                        'was not recorded. Check the changes on the Changes tab, then submit your review there.'
                    )
                )
