"""
Tests for the review submission view.
"""

import re
from datetime import timedelta
from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import escape
from netbox_branching.models import Branch
from users.models import User

from netbox_change_control.choices import ChangeRequestStatusChoices, ReviewDecisionChoices
from netbox_change_control.models import ChangeRequest, Review
from netbox_change_control.tests.base import ChangeControlTestCase
from netbox_change_control.views import SubmitReviewView


class SubmitReviewTest(ChangeControlTestCase):
    branch_prefix = 'view'

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # The view restricts the reviewer queryset, so the submitter needs to see users.
        cls.reviewer.is_superuser = True
        cls.reviewer.save()

    def _post(self, decision, comment=''):
        request = RequestFactory().post(
            '/', {'decision': decision, 'comment': comment, 'branch_state': timezone.now().isoformat()}
        )
        request.user = self.reviewer
        # The view adds messages, which need a backing store on a synthetic request.
        from django.contrib.messages.storage.fallback import FallbackStorage

        request.session = {}
        request._messages = FallbackStorage(request)
        return SubmitReviewView().post(request, pk=self.cr.pk)

    def test_submitting_the_approval_which_approves_emits_the_event_once(self):
        """
        Saving the review already moves the status, so the view must not announce the same
        transition a second time from the change request it loaded before the save.
        """
        from unittest.mock import patch

        from netbox_change_control.events import CHANGE_REQUEST_APPROVED

        with patch('extras.events.flush_events') as flush:
            with self.captureOnCommitCallbacks(execute=True):
                self._post(ReviewDecisionChoices.APPROVE, 'looks good')

        emitted = [event['event_type'] for call in flush.call_args_list for event in call.args[0]]
        self.assertEqual(emitted.count(CHANGE_REQUEST_APPROVED), 1)

    def test_a_failed_edit_does_not_destroy_the_existing_review(self):
        """
        Requesting changes without a comment fails validation. The reviewer's previous
        approval must survive; an earlier version wrote first and deleted on failure.
        """
        self._post(ReviewDecisionChoices.APPROVE, 'looks good')
        self.assertEqual(Review.objects.filter(change_request=self.cr).count(), 1)

        self._post(ReviewDecisionChoices.REJECT, '')

        review = Review.objects.get(change_request=self.cr, reviewer=self.reviewer)
        self.assertEqual(review.decision, ReviewDecisionChoices.APPROVE)
        self.assertEqual(review.comment, 'looks good')
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.status, ChangeRequestStatusChoices.APPROVED)

    def test_a_request_finished_after_the_validation_takes_no_review(self):
        validate = Review.full_clean

        def abandon_after_validation(review, *args, **kwargs):
            validate(review, *args, **kwargs)
            # The form also validates a review of its own, which has no reviewer yet.
            if review.reviewer_id:
                ChangeRequest.objects.get(pk=self.cr.pk).abandon()

        with patch.object(Review, 'full_clean', abandon_after_validation):
            self._post(ReviewDecisionChoices.APPROVE, 'too late')
        self.assertFalse(self.cr.reviews.exists())

        self.cr.reopen()
        self._post(ReviewDecisionChoices.APPROVE, 'in time')
        with patch.object(Review, 'full_clean', abandon_after_validation):
            self._post(ReviewDecisionChoices.REJECT, 'too late')
        self.assertEqual(self.cr.reviews.get().comment, 'in time')

    def test_a_failed_first_submission_creates_nothing(self):
        self._post(ReviewDecisionChoices.REJECT, '')
        self.assertEqual(Review.objects.filter(change_request=self.cr).count(), 0)


class ReviewOfAnOldPageTest(ChangeControlTestCase):
    """
    A review covers the changes it was read from: what the Changes tab showed, or for a decision
    changed on the edit form, which shows none, what the review already covered.

    Moving the change window stands in for a branch edit: both are the newest change a review is
    compared with, and a test branch has no change log.
    """

    branch_prefix = 'oldpage'

    def setUp(self):
        super().setUp()
        self.reviewer.is_superuser = True
        self.reviewer.save()
        self.client.force_login(self.reviewer)
        self.changes = reverse('plugins:netbox_change_control:changerequest_changes', args=[self.cr.pk])

    def _state(self):
        return self._state_in(self.client.get(self.changes))

    @staticmethod
    def _state_in(response):
        found = re.search(r'name="branch_state" value="([^"]*)"', response.content.decode())
        return found.group(1) if found else ''

    def _move_the_window(self):
        self.cr.refresh_from_db()
        self.cr.scheduled_end = (self.cr.scheduled_end or timezone.now()) + timedelta(days=1)
        self.cr.save()

    def _review(self, state, decision=ReviewDecisionChoices.APPROVE):
        url = reverse('plugins:netbox_change_control:changerequest_review', args=[self.cr.pk])
        self.client.post(url, {'decision': decision, 'comment': 'Seen', 'branch_state': state})
        return self._status()

    def _edit(self, decision, comment='Seen'):
        url = reverse('plugins:netbox_change_control:review_edit', args=[self.cr.reviews.get().pk])
        return self.client.post(url, {'decision': decision, 'comment': comment})

    def _status(self):
        self.cr.refresh_from_db()
        return self.cr.status

    def test_the_review_form_refuses_a_review_of_an_older_state(self):
        seen = self._state()
        self._move_the_window()

        self.assertEqual(self._review(seen), ChangeRequestStatusChoices.NEEDS_REVIEW)
        self.assertFalse(self.cr.reviews.exists())

        self.assertEqual(self._review(self._state()), ChangeRequestStatusChoices.APPROVED)

    def test_only_the_page_which_shows_the_changes_has_the_review_form(self):
        """
        A form on another page would cover a change made after the reviewer read the Changes tab.
        """
        for page in (
            self.cr.get_absolute_url(),
            reverse('plugins:netbox_change_control:changerequest_reviews', args=[self.cr.pk]),
        ):
            with self.subTest(page=page):
                response = self.client.get(page)
                self.assertEqual(self._state_in(response), '')
                self.assertContains(response, f'href="{self.changes}" class="btn btn-success"')

    def test_a_change_made_while_the_page_is_built_is_shown_or_not_covered(self):
        from netbox_change_control.views import comments, reviews

        def window():
            self.cr.refresh_from_db()
            return date_format(timezone.localtime(self.cr.scheduled_end), 'DATETIME_FORMAT')

        self._move_the_window()
        for name, module, function in (
            ('before the state is read', reviews, 'review_snapshot_time'),
            ('after the state is read', comments, 'build_change_rows'),
        ):
            with self.subTest(name):
                self.cr.reviews.all().delete()
                read = getattr(module, function)

                def move_first(*args, read=read):
                    self._move_the_window()
                    return read(*args)

                with patch.object(module, function, move_first):
                    page = self.client.get(self.changes)
                approved = self._review(self._state_in(page)) == ChangeRequestStatusChoices.APPROVED
                self.assertEqual(approved, window() in page.content.decode())

    def test_a_refused_review_comes_back_once_in_the_form(self):
        self._review(self._state(), ReviewDecisionChoices.COMMENT)
        self._move_the_window()
        cases = (
            ('older state', timezone.now() - timedelta(days=1), 'Typed <b> text'),
            ('no comment', timezone.now(), ''),
        )
        for name, state, comment in cases:
            with self.subTest(name):
                url = reverse('plugins:netbox_change_control:changerequest_review', args=[self.cr.pk])
                sent = {'decision': ReviewDecisionChoices.REJECT, 'comment': comment, 'branch_state': state.isoformat()}

                refused = self.client.post(url, sent, follow=True)
                self.assertContains(refused, '<option value="reject" selected>')
                self.assertContains(refused, f'placeholder="Comment">{escape(comment)}</textarea>')

                next_visit = self.client.get(self.changes)
                self.assertContains(next_visit, '<option value="comment" selected>')
                self.assertContains(next_visit, 'placeholder="Comment">Seen</textarea>')

    def test_the_edit_form_refuses_a_new_decision_on_an_older_state(self):
        self._review(self._state(), ReviewDecisionChoices.REJECT)
        self._edit(ReviewDecisionChoices.APPROVE)
        self.assertEqual(self._status(), ChangeRequestStatusChoices.APPROVED)
        self._move_the_window()

        self._edit(ReviewDecisionChoices.REJECT)
        self.assertEqual(self.cr.reviews.get().decision, ReviewDecisionChoices.APPROVE)

        self._edit(ReviewDecisionChoices.APPROVE, comment='Typo corrected')
        self.assertEqual(self.cr.reviews.get().comment, 'Typo corrected')
        self.assertTrue(self.cr.reviews.get().is_stale)

    def test_a_state_in_the_future_does_not_cover_later_changes(self):
        later = (timezone.now() + timedelta(days=365)).isoformat()

        self.assertEqual(self._review(later), ChangeRequestStatusChoices.APPROVED)
        self._move_the_window()

        self.assertEqual(self._status(), ChangeRequestStatusChoices.NEEDS_REVIEW)

    def test_a_change_made_while_the_review_is_saved_makes_it_stale(self):
        review = Review(change_request=self.cr, reviewer=self.reviewer, decision=ReviewDecisionChoices.APPROVE)
        review.seen_change_time = timezone.now()
        review.full_clean()
        self._move_the_window()

        review.save()

        self.assertTrue(review.is_stale)

    def test_a_review_without_a_state_is_refused(self):
        self.assertEqual(self._review(''), ChangeRequestStatusChoices.NEEDS_REVIEW)
        self.assertFalse(self.cr.reviews.exists())


class ReviewEditPermissionTest(TestCase):
    """
    A review is a personal statement. Anyone holding change_review could otherwise turn a
    colleague's "request changes" into an approval, which defeats the gate with one form
    post, or reassign a review to forge somebody else's position.
    """

    @classmethod
    def setUpTestData(cls):
        from django.contrib.contenttypes.models import ContentType
        from users.models import ObjectPermission

        cls.mine = User.objects.create(username='mine')
        cls.theirs = User.objects.create(username='theirs')
        cls.admin = User.objects.create(username='root', is_superuser=True)
        cls.author = User.objects.create(username='author2')

        branch = Branch.objects.create(name='review-perms')
        cls.cr = ChangeRequest.objects.create(branch=branch, title='T', requester=cls.author)
        cls.my_review = Review.objects.create(
            change_request=cls.cr, reviewer=cls.mine, decision=ReviewDecisionChoices.APPROVE
        )
        cls.their_review = Review.objects.create(
            change_request=cls.cr,
            reviewer=cls.theirs,
            decision=ReviewDecisionChoices.REJECT,
            comment='no',
        )

        # A full change permission on reviews, as an ordinary reviewer would hold.
        permission = ObjectPermission.objects.create(name='edit-reviews', actions=['view', 'change'])
        permission.users.add(cls.mine)
        permission.object_types.set([ContentType.objects.get_for_model(Review)])

    def _edit_url(self, review):
        from django.urls import reverse

        return reverse('plugins:netbox_change_control:review_edit', args=[review.pk])

    def test_a_reviewer_can_edit_their_own_review(self):
        self.client.force_login(self.mine)
        self.assertEqual(self.client.get(self._edit_url(self.my_review)).status_code, 200)

    def test_a_reviewer_cannot_edit_somebody_elses_review(self):
        self.client.force_login(self.mine)
        self.assertEqual(self.client.get(self._edit_url(self.their_review)).status_code, 404)

    def test_a_superuser_can_edit_any_review(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self._edit_url(self.their_review)).status_code, 200)

    def test_the_form_cannot_reassign_the_review(self):
        """
        Neither the reviewer nor the change request is exposed, so a post cannot move a
        review onto another person or another request.
        """
        from netbox_change_control import forms

        fields = set(forms.ReviewEditForm().fields)
        self.assertNotIn('reviewer', fields)
        self.assertNotIn('change_request', fields)
        self.assertIn('decision', fields)
        self.assertIn('comment', fields)

    def test_posting_a_reviewer_is_ignored(self):
        self.client.force_login(self.mine)
        self.client.post(
            self._edit_url(self.my_review),
            {
                'decision': ReviewDecisionChoices.COMMENT,
                'comment': 'edited',
                'reviewer': self.theirs.pk,
                'change_request': self.cr.pk,
            },
        )
        self.my_review.refresh_from_db()
        self.assertEqual(self.my_review.reviewer, self.mine)
        self.assertEqual(self.my_review.comment, 'edited')
