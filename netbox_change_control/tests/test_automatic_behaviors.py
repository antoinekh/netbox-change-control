"""
Tests for the automatic behaviours: stale review detection, approval invalidation, policy
reevaluation and completion on merge.
"""

from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone
from netbox_branching.models import Branch
from netbox_branching.signals import post_merge
from users.models import User

from netbox_change_control.choices import ChangeRequestStatusChoices, ReviewDecisionChoices
from netbox_change_control.models import Policy, Review
from netbox_change_control.notifications import pending_reviewers
from netbox_change_control.tests.base import ChangeControlTestCase


class AutomaticBehaviorTestCase(ChangeControlTestCase):
    branch_prefix = 'auto'

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.outsider = User.objects.create(username='outsider')


class PolicyReevaluationTest(AutomaticBehaviorTestCase):
    def test_raising_the_minimum_revokes_approval(self):
        self._approve()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

        self.rule.min_reviews = 2
        self.rule.save()

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_removing_the_reviewer_group_revokes_approval(self):
        self._approve()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

        self.rule.groups.remove(self.group)

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_reviewer_leaving_the_group_revokes_approval(self):
        self._approve()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

        self.reviewer.groups.remove(self.group)

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_reviewer_joining_the_group_grants_approval(self):
        self._approve(user=self.outsider)
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

        self.outsider.groups.add(self.group)

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

    def test_joining_through_the_group_side_grants_approval(self):
        self._approve(user=self.outsider)

        self.group.users.add(self.outsider)

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

    def test_clearing_the_reviewer_groups_revokes_approval(self):
        self._approve()

        self.reviewer.groups.clear()

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_clearing_the_group_revokes_approval(self):
        self._approve()

        self.group.users.clear()

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_a_group_no_rule_names_refreshes_nothing(self):
        """
        A single sign-on or LDAP sync can rewrite memberships at every login, so a group no
        rule names must cost nothing.
        """
        from users.models import Group

        unrelated = Group.objects.create(name='Unrelated')
        with patch('netbox_change_control.receivers.status.schedule_refresh') as refresh:
            self.outsider.groups.add(unrelated)
            unrelated.users.add(self.reviewer)
            self.outsider.groups.clear()
        refresh.assert_not_called()

    def test_disabling_the_policy_removes_its_rules(self):
        self._approve()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

        self.policy.enabled = False
        self.policy.save()

        # With no enabled rules left the request cannot be satisfied.
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)


class DeactivatedReviewerTest(AutomaticBehaviorTestCase):
    """
    A deactivated account can no longer vouch for a change. The record of a merge keeps it.
    """

    def _set_active(self, is_active):
        user = User.objects.get(pk=self.reviewer.pk)
        user.is_active = is_active
        user.save()
        self.cr.refresh_from_db()

    def test_the_approval_counts_only_while_the_account_is_active(self):
        for named_by in ('group', 'user'):
            with self.subTest(named_by=named_by):
                if named_by == 'user':
                    self.rule.users.set([self.reviewer])
                    self.rule.groups.clear()
                Review.objects.filter(change_request=self.cr).delete()
                self._approve()
                self.cr.refresh_from_db()
                self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

                self._set_active(False)
                self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)
                self.assertIn(self.reviewer.username, ' '.join(self.cr.evaluate().other_reasons()))
                self.assertNotIn(self.reviewer, pending_reviewers(self.cr))
                self.assertFalse(self.rule.reviewer_summary.anybody)

                self._set_active(True)
                self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

    def test_a_rejection_still_blocks(self):
        Review.objects.create(
            change_request=self.cr, reviewer=self.reviewer, decision=ReviewDecisionChoices.REJECT, comment='No'
        )

        self._set_active(False)

        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.REJECTED)

    def test_a_completed_request_keeps_the_approval_in_its_record(self):
        self._approve()
        post_merge.send(sender=Branch, branch=self.branch, user=self.requester)

        self._set_active(False)

        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.COMPLETED)
        self.assertTrue(self.cr.evaluate().satisfied)

    def test_a_save_that_leaves_the_account_active_refreshes_nothing(self):
        """
        A single sign-on can save the user at every login.
        """
        with patch('netbox_change_control.receivers.status.schedule_refresh') as refresh:
            self._set_active(True)
        refresh.assert_not_called()


class CompletionOnMergeTest(AutomaticBehaviorTestCase):
    def test_completed_request_stays_completed(self):
        self._approve()
        post_merge.send(sender=Branch, branch=self.branch, user=self.requester)
        self.cr.refresh_from_db()

        # Any later evaluation must not reopen a merged request.
        self.rule.min_reviews = 5
        self.rule.save()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.COMPLETED)

    def test_a_merge_completes_a_request_that_was_not_approved(self):
        """
        With the merge gate off any branch can merge, and the record must say it did.
        """
        self.cr.abandon()

        post_merge.send(sender=Branch, branch=self.branch, user=self.requester)

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.COMPLETED)

    def test_merge_gate_refuses_a_completed_request(self):
        from netbox_change_control.validators import require_approved_change_request

        self._approve()
        post_merge.send(sender=Branch, branch=self.branch, user=self.requester)
        indicator = require_approved_change_request(self.branch)
        self.assertFalse(indicator.permitted)
        self.assertIn('already completed', indicator.message)


class BranchClockTestCase(AutomaticBehaviorTestCase):
    """
    A test branch has no provisioned schema, so `get_unmerged_changes()` is always empty and
    nothing would ever look stale. The branch timestamp is therefore driven by a controlled
    clock; the receiver wiring under test is real.

    Set `branch_starts_empty` for a branch which holds no change until the test records one.
    """

    branch_starts_empty = False

    def setUp(self):
        super().setUp()
        self.clock = {'now': None if self.branch_starts_empty else timezone.now()}
        self.patcher = patch(
            'netbox_change_control.policy.last_change_time',
            side_effect=lambda branch: self.clock['now'],
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def _record_branch_change(self, at=None):
        """
        Write an ObjectChange as if an object had been edited inside the branch, and move the
        branch clock to `at`, or else forward so existing reviews fall behind.
        """
        import uuid

        from core.choices import ObjectChangeActionChoices
        from core.models import ObjectChange
        from django.contrib.contenttypes.models import ContentType
        from netbox_branching.contextvars import active_branch

        self.clock['now'] = at or timezone.now() + timedelta(minutes=5)

        token = active_branch.set(self.branch)
        try:
            ObjectChange.objects.create(
                changed_object_type=ContentType.objects.get_for_model(Policy),
                changed_object_id=self.policy.pk,
                object_repr='some object',
                action=ObjectChangeActionChoices.ACTION_UPDATE,
                request_id=uuid.uuid4(),
                user=self.requester,
                user_name=self.requester.username,
            )
        finally:
            active_branch.reset(token)


class BranchChangeInvalidationTest(BranchClockTestCase):
    """
    Editing an object inside a branch must invalidate an existing approval.

    No review or policy signal fires for such an edit, so without a dedicated hook the stored
    status stays "Approved" while the evaluation says otherwise.
    """

    def test_editing_the_branch_reverts_an_approved_request(self):
        self._approve()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

        self._record_branch_change()

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_the_stale_review_no_longer_counts(self):
        review = self._approve()
        self._record_branch_change()

        review.refresh_from_db()
        self.assertTrue(review.is_stale)

        evaluation = self.cr.evaluate()
        self.assertEqual(len(evaluation.stale), 1)
        self.assertFalse(evaluation.satisfied)

    def test_a_fresh_review_after_the_change_approves_again(self):
        self._approve()
        self._record_branch_change()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

        # Re-submitting takes a new snapshot, so the review is current again. The review
        # form passes refresh_snapshot=True because clicking submit restates a position.
        review = Review.objects.get(change_request=self.cr, reviewer=self.reviewer)
        review.save(refresh_snapshot=True)

        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

    def test_an_incidental_save_does_not_revalidate_a_stale_review(self):
        """
        Correcting a typo in the comment, a bulk edit, or an API PATCH of an unrelated field
        must not silently refresh the snapshot. Doing so would revalidate an approval against
        branch content the reviewer never saw.
        """
        self._approve()
        self._record_branch_change()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

        review = Review.objects.get(change_request=self.cr, reviewer=self.reviewer)
        review.comment = 'fixing a typo'
        review.save()

        review.refresh_from_db()
        self.assertTrue(review.is_stale)
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_changing_the_decision_takes_a_new_snapshot(self):
        """
        A changed decision is a genuine restatement, so it revalidates on its own.
        """
        self._approve()
        self._record_branch_change()

        review = Review.objects.get(change_request=self.cr, reviewer=self.reviewer)
        review.decision = ReviewDecisionChoices.REJECT
        review.comment = 'Not after that change'
        review.save()

        review.refresh_from_db()
        self.assertFalse(review.is_stale)


class EmptyBranchApprovalTest(BranchClockTestCase):
    """
    An approval given while the branch holds nothing yet covers nothing.

    With no change in the branch there was no branch state to record, and a review with no
    recorded state was treated as current for ever. Approving an empty branch and then adding
    the real change to it walked past the gate.
    """

    branch_starts_empty = True
    # No checks, so the gate decides on the approval alone.
    policy_checks = ()

    def test_the_approval_records_a_branch_state(self):
        review = self._approve()
        self.assertIsNotNone(review.branch_change_time)

    def test_the_first_change_makes_the_approval_stale(self):
        review = self._approve()
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

        self._record_branch_change()

        review.refresh_from_db()
        self.assertTrue(review.is_stale)
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_an_edit_still_uncommitted_during_the_approval_makes_it_stale(self):
        started = timezone.now()
        review = self._approve()

        self._record_branch_change(at=started)

        review.refresh_from_db()
        self.assertTrue(review.is_stale)

    def test_the_gate_refuses_the_merge(self):
        from netbox_change_control.validators import require_approved_change_request

        self._approve()
        self._record_branch_change()

        self.assertFalse(require_approved_change_request(self.branch).permitted)

    def test_a_deleted_branch_still_leaves_the_review_current(self):
        """
        A request whose branch is gone is a record only, with nothing left to change.
        """
        review = self._approve()
        self.branch.delete()

        review = Review.objects.get(pk=review.pk)
        self.assertIsNone(review.change_request.branch)
        self.assertFalse(review.is_stale)

    def test_the_migration_gives_a_branch_state_to_old_reviews(self):
        from importlib import import_module

        from django.apps import apps

        from netbox_change_control.models import ChangeRequest

        migration = import_module('netbox_change_control.migrations.0010_snapshot_reviews_of_empty_branches')
        live = self._approve()
        Review.objects.filter(pk=live.pk).update(branch_change_time=None)
        record = ChangeRequest.objects.create(branch=None, title='Gone', requester=self.requester)
        gone = Review.objects.create(change_request=record, reviewer=self.reviewer, decision='approve')

        migration.snapshot_reviews_of_empty_branches(apps, None)

        live.refresh_from_db()
        gone.refresh_from_db()
        self.assertEqual(live.branch_change_time, live.created)
        self.assertIsNone(gone.branch_change_time)


class OneStalenessRuleTest(BranchClockTestCase):
    """
    The review's own answer and the evaluation's answer come from one rule, so the page, which
    reads the first, and the merge gate, which reads the second, cannot disagree.
    """

    policy_checks = ()

    def _both(self, review):
        review.refresh_from_db()
        return review.is_stale, review in self.cr.evaluate().stale

    def test_they_agree_before_the_branch_moves(self):
        self.assertEqual(self._both(self._approve()), (False, False))

    def test_they_agree_after_the_branch_moves(self):
        review = self._approve()
        self._record_branch_change()
        self.assertEqual(self._both(review), (True, True))

    def test_they_agree_on_a_review_with_no_branch_state(self):
        review = self._approve()
        Review.objects.filter(pk=review.pk).update(branch_change_time=None)
        self._record_branch_change()
        self.assertEqual(self._both(review), (False, False))
