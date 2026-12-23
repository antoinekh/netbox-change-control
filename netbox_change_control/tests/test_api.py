"""
REST API tests.

These matter most for the check-reporting flow, which is how a CI pipeline talks to the
plugin and is otherwise only covered by hand.
"""

from django.db import transaction
from django.urls import reverse
from netbox_branching.models import Branch
from rest_framework import status
from users.models import ObjectPermission, User
from utilities.exceptions import AbortRequest
from utilities.testing import APITestCase

from netbox_change_control.choices import ChangeRequestStatusChoices, MergeCheckStatusChoices, ReviewDecisionChoices
from netbox_change_control.models import (
    ChangeRequest,
    MergeCheck,
    Review,
)


class ChangeControlAPITestCase(APITestCase):
    """
    APITestCase gives us a non-superuser account plus token auth, so these tests exercise
    the permission layer rather than bypassing it.
    """

    def _grant(self, actions, *models):
        from django.contrib.contenttypes.models import ContentType

        permission = ObjectPermission.objects.create(
            name=f'test-{"-".join(actions)}-{id(models)}', actions=list(actions)
        )
        permission.users.add(self.user)
        permission.object_types.set([ContentType.objects.get_for_model(model) for model in models])
        return permission


class ReviewAPITest(ChangeControlAPITestCase):
    def setUp(self):
        super().setUp()
        self.branch = Branch.objects.create(name='review-branch')
        self.requester = User.objects.create(username='requester')
        self.reviewer = User.objects.create(username='reviewer')
        self.cr = ChangeRequest.objects.create(branch=self.branch, title='T', requester=self.requester)

    def test_a_second_review_by_the_same_user_is_rejected(self):
        # Attributed to the caller, because that is who the second POST would be attributed to.
        Review.objects.create(change_request=self.cr, reviewer=self.user, decision=ReviewDecisionChoices.APPROVE)
        self._grant(['view', 'add'], Review)
        url = reverse('plugins-api:netbox_change_control-api:review-list')
        response = self.client.post(
            url,
            {
                'change_request': self.cr.pk,
                'decision': ReviewDecisionChoices.REJECT,
                'comment': 'changed my mind',
            },
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)


class ReviewAttributionTest(ChangeControlAPITestCase):
    """
    A review is a personal statement. The API must record it as the caller.

    The object form stopped offering `reviewer` for this reason, but the API still accepted
    one, so any token holding `add_review` could post an approval attributed to a colleague
    and satisfy a rule that colleague was the only eligible member of.
    """

    def setUp(self):
        super().setUp()
        self.branch = Branch.objects.create(name='review-attribution')
        self.requester = User.objects.create(username='attribution-requester')
        self.colleague = User.objects.create(username='colleague')
        self.cr = ChangeRequest.objects.create(branch=self.branch, title='T', requester=self.requester)

    def test_a_review_is_recorded_as_the_caller(self):
        self._grant(['view', 'add'], Review)
        url = reverse('plugins-api:netbox_change_control-api:review-list')
        response = self.client.post(
            url,
            {'change_request': self.cr.pk, 'decision': 'approve', 'comment': 'fine'},
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(Review.objects.get(pk=response.data['id']).reviewer, self.user)

    def test_naming_somebody_else_is_ignored(self):
        self._grant(['view', 'add'], Review)
        url = reverse('plugins-api:netbox_change_control-api:review-list')
        response = self.client.post(
            url,
            {
                'change_request': self.cr.pk,
                'reviewer': self.colleague.pk,
                'decision': 'approve',
                'comment': 'not mine to give',
            },
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        review = Review.objects.get(pk=response.data['id'])
        self.assertEqual(review.reviewer, self.user)
        self.assertNotEqual(review.reviewer, self.colleague)


class ReviewOwnershipAPITest(ChangeControlAPITestCase):
    """
    A review is a personal statement, so only its reviewer may rewrite it over the API.

    The edit form narrows to the caller's own reviews, but the API did not, so a token holding
    `change_review` could turn a colleague's "request changes" into an approval still
    attributed to that colleague, which is the gate defeated by one request.
    """

    def setUp(self):
        super().setUp()
        requester = User.objects.create(username='ownership-requester')
        self.colleague = User.objects.create(username='ownership-colleague')
        self.cr = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='review-ownership'), title='T', requester=requester
        )
        self.theirs = Review.objects.create(
            change_request=self.cr, reviewer=self.colleague, decision=ReviewDecisionChoices.REJECT, comment='no'
        )
        self.mine = Review.objects.create(
            change_request=self.cr, reviewer=self.user, decision=ReviewDecisionChoices.APPROVE
        )
        self._grant(['view', 'change', 'delete'], Review)

    def _detail(self, review):
        return reverse('plugins-api:netbox_change_control-api:review-detail', args=[review.pk])

    def test_a_colleague_review_cannot_be_patched(self):
        response = self.client.patch(self._detail(self.theirs), {'decision': 'approve'}, format='json', **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
        self.theirs.refresh_from_db()
        self.assertEqual(self.theirs.decision, ReviewDecisionChoices.REJECT)

    def test_a_colleague_review_cannot_be_replaced(self):
        response = self.client.put(
            self._detail(self.theirs),
            {'change_request': self.cr.pk, 'decision': 'approve', 'comment': ''},
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
        self.theirs.refresh_from_db()
        self.assertEqual(self.theirs.decision, ReviewDecisionChoices.REJECT)

    def test_a_bulk_update_naming_a_colleague_review_is_refused(self):
        url = reverse('plugins-api:netbox_change_control-api:review-list')
        response = self.client.patch(
            url,
            [{'id': self.mine.pk, 'comment': 'mine'}, {'id': self.theirs.pk, 'decision': 'approve'}],
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.theirs.refresh_from_db()
        self.assertEqual(self.theirs.decision, ReviewDecisionChoices.REJECT)

    def test_an_own_review_can_be_patched(self):
        response = self.client.patch(self._detail(self.mine), {'comment': 'still fine'}, format='json', **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.comment, 'still fine')

    def test_a_superuser_can_patch_any_review(self):
        self.user.is_superuser = True
        self.user.save()
        response = self.client.patch(self._detail(self.theirs), {'comment': 'moderated'}, format='json', **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_a_review_cannot_be_moved_to_another_change_request(self):
        """
        A review answers the change it was given on. Moved, it would keep the branch state of
        the first request and skip the restatement the review form asks for.
        """
        other = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='review-ownership-other'), title='Other', requester=self.cr.requester
        )
        response = self.client.patch(
            self._detail(self.mine), {'change_request': other.pk}, format='json', **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.change_request, self.cr)

    def test_a_full_update_naming_the_same_change_request_is_accepted(self):
        response = self.client.put(
            self._detail(self.mine),
            {'change_request': self.cr.pk, 'decision': 'approve', 'comment': 'restated'},
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_deleting_stays_model_wide(self):
        """
        Deletion follows NetBox's own model and is narrowed with a constraint, as documented.
        """
        response = self.client.delete(self._detail(self.theirs), **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)


class CheckRequirednessTest(ChangeControlAPITestCase):
    """
    A reporter cannot decide whether its own check counts.
    """

    def setUp(self):
        super().setUp()
        self.branch = Branch.objects.create(name='check-required')
        self.requester = User.objects.create(username='required-requester')
        self.cr = ChangeRequest.objects.create(branch=self.branch, title='T', requester=self.requester)
        self.check = MergeCheck.objects.create(
            change_request=self.cr,
            name='ci',
            label='CI',
            required=True,
            status=MergeCheckStatusChoices.PENDING,
        )

    def test_required_cannot_be_written(self):
        self._grant(['view', 'change'], MergeCheck)
        url = reverse('plugins-api:netbox_change_control-api:mergecheck-detail', args=[self.check.pk])
        response = self.client.patch(url, {'required': False}, format='json', **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.check.refresh_from_db()
        self.assertTrue(self.check.required)

    def test_a_result_can_still_be_reported(self):
        self._grant(['view', 'change'], MergeCheck)
        url = reverse('plugins-api:netbox_change_control-api:mergecheck-detail', args=[self.check.pk])
        response = self.client.patch(
            url,
            {'status': 'success', 'summary': '42 tests passed'},
            format='json',
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.check.refresh_from_db()
        self.assertEqual(self.check.status, MergeCheckStatusChoices.SUCCESS)
        self.assertEqual(self.check.summary, '42 tests passed')


class InProcessCheckResultTest(ChangeControlAPITestCase):
    """
    Only the function registered for a check knows its result, so the API refuses one.
    """

    def setUp(self):
        from netbox_change_control.checks import CheckResult, register_check
        from netbox_change_control.checks import _registry as check_registry

        super().setUp()
        register_check('probe', 'Probe', lambda cr: CheckResult.failed('broken'))
        self.addCleanup(check_registry.pop, 'probe', None)
        self.cr = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='in-process'), title='T', requester=User.objects.create(username='r')
        )
        self.check = self.cr.checks.get(name='probe')
        self.url = reverse('plugins-api:netbox_change_control-api:mergecheck-detail', args=[self.check.pk])
        self._grant(['view', 'change'], MergeCheck)

    def test_a_result_is_refused(self):
        response = self.client.patch(self.url, {'status': 'success'}, format='json', **self.header)

        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.check.refresh_from_db()
        self.assertEqual(self.check.status, MergeCheckStatusChoices.FAILURE)

    def test_sending_the_stored_result_back_is_accepted(self):
        response = self.client.patch(self.url, {'status': 'failure', 'summary': 'broken'}, format='json', **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)


class ReportedCheckRowTest(ChangeControlAPITestCase):
    """
    A report writes a result. The row's name and label belong to the configuration.
    """

    def setUp(self):
        super().setUp()
        self.cr = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='reported'), title='T', requester=User.objects.create(username='r')
        )
        self.check = MergeCheck.objects.create(change_request=self.cr, name='ci', label='CI')
        self.url = reverse('plugins-api:netbox_change_control-api:mergecheck-detail', args=[self.check.pk])
        self._grant(['view', 'change'], MergeCheck)

    def _report(self, data):
        self.assertHttpStatus(self.client.patch(self.url, data, format='json', **self.header), status.HTTP_200_OK)
        self.check.refresh_from_db()
        return self.check

    def test_the_name_and_label_cannot_be_written(self):
        check = self._report({'name': 'other', 'label': 'Other'})

        self.assertEqual((check.name, check.label), ('ci', 'CI'))

    def test_a_reported_result_is_dated(self):
        self.assertIsNone(self.check.completed)

        self.assertIsNotNone(self._report({'status': 'failure'}).completed)

    def test_a_finished_request_refuses_a_report(self):
        ChangeRequest.objects.filter(pk=self.cr.pk).update(status=ChangeRequestStatusChoices.COMPLETED)

        response = self.client.patch(self.url, {'status': 'success'}, format='json', **self.header)

        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.check.refresh_from_db()
        self.assertEqual(self.check.status, MergeCheckStatusChoices.PENDING)

    def test_a_check_waiting_for_a_result_has_no_date(self):
        self._report({'status': 'failure'})

        self.assertIsNone(self._report({'status': 'running'}).completed)


class ChangeRequestRequesterTest(ChangeControlAPITestCase):
    """
    The requester is the caller. A chosen one could approve their own change under a colleague's
    name, or have an automatic merge run as somebody else.
    """

    def setUp(self):
        super().setUp()
        self.colleague = User.objects.create(username='colleague')
        self.branch = Branch.objects.create(name='requester-branch')
        self._grant(['view', 'add', 'change'], ChangeRequest)

    def test_a_new_request_belongs_to_the_caller(self):
        url = reverse('plugins-api:netbox_change_control-api:changerequest-list')
        response = self.client.post(
            url, {'branch': self.branch.pk, 'title': 'T', 'requester': self.colleague.pk}, format='json', **self.header
        )

        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(ChangeRequest.objects.get(pk=response.data['id']).requester, self.user)

    def test_the_requester_cannot_be_changed(self):
        cr = ChangeRequest.objects.create(branch=self.branch, title='T', requester=self.user)
        url = reverse('plugins-api:netbox_change_control-api:changerequest-detail', args=[cr.pk])

        self.client.patch(url, {'requester': self.colleague.pk}, format='json', **self.header)

        cr.refresh_from_db()
        self.assertEqual(cr.requester, self.user)


class ChangeRequestBranchTest(ChangeControlAPITestCase):
    """
    A change request stays on its branch: its reviews, policies and checks describe that branch.
    """

    def setUp(self):
        super().setUp()
        self.cr = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='reviewed-branch'), title='T', requester=self.user
        )
        self.other = Branch.objects.create(name='unreviewed-branch')
        self._grant(['view', 'change'], ChangeRequest)

    def test_the_api_refuses_a_move(self):
        url = reverse('plugins-api:netbox_change_control-api:changerequest-detail', args=[self.cr.pk])

        response = self.client.patch(url, {'branch': self.other.pk}, format='json', **self.header)

        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.branch.name, 'reviewed-branch')

    def test_the_model_refuses_a_move(self):
        from django.core.exceptions import ValidationError

        cr = ChangeRequest.objects.get(pk=self.cr.pk)
        cr.branch = self.other

        with self.assertRaises(ValidationError):
            cr.full_clean()

    def test_the_edit_form_keeps_the_branch(self):
        from netbox_change_control.forms import ChangeRequestForm

        cr = ChangeRequest.objects.get(pk=self.cr.pk)
        form = ChangeRequestForm(data={'branch': self.other.pk, 'title': 'Renamed', 'priority': 'medium'}, instance=cr)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().branch.name, 'reviewed-branch')


class FinishedRequestIsReadOnlyTest(ChangeControlAPITestCase):
    """
    A finished request is the record of a decision. Its tags and comments stay open for notes.
    """

    def setUp(self):
        super().setUp()
        self.cr = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='finished'), title='T', requester=self.user
        )
        ChangeRequest.objects.filter(pk=self.cr.pk).update(status=ChangeRequestStatusChoices.COMPLETED)
        self.url = reverse('plugins-api:netbox_change_control-api:changerequest-detail', args=[self.cr.pk])
        self._grant(['view', 'change'], ChangeRequest)

    def test_the_record_cannot_be_rewritten(self):
        response = self.client.patch(self.url, {'title': 'Rewritten'}, format='json', **self.header)

        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.cr.refresh_from_db()
        self.assertEqual(self.cr.title, 'T')

    def test_comments_can_still_be_added(self):
        response = self.client.patch(self.url, {'comments': 'Post-merge note'}, format='json', **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_its_reviews_cannot_be_added_rewritten_or_deleted(self):
        cr = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='finished-review'),
            title='T',
            requester=User.objects.create(username='finished-requester'),
        )
        review = Review.objects.create(change_request=cr, reviewer=self.user, decision=ReviewDecisionChoices.APPROVE)
        unreviewed = ChangeRequest.objects.create(
            branch=Branch.objects.create(name='finished-unreviewed'), title='T', requester=cr.requester
        )
        self._grant(['view', 'add', 'change', 'delete'], Review)
        reviews = reverse('plugins-api:netbox_change_control-api:review-list')
        own_review = reverse('plugins-api:netbox_change_control-api:review-detail', args=[review.pk])

        for finished in ChangeRequestStatusChoices.TERMINAL:
            ChangeRequest.objects.filter(pk__in=(cr.pk, unreviewed.pk)).update(status=finished)
            with self.subTest(status=finished, write='add'):
                data = {'change_request': unreviewed.pk, 'decision': 'approve'}
                response = self.client.post(reviews, data, format='json', **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertFalse(unreviewed.reviews.exists())
            with self.subTest(status=finished, write='change'):
                data = {'decision': 'reject', 'comment': 'After the fact'}
                response = self.client.patch(own_review, data, format='json', **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                review.refresh_from_db()
                self.assertEqual(review.decision, ReviewDecisionChoices.APPROVE)
            with self.subTest(status=finished, write='delete'):
                response = self.client.delete(own_review, **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                with self.assertRaises(AbortRequest), transaction.atomic():
                    cr.reviews.all().delete()
                self.assertTrue(cr.reviews.exists())

        cr.delete()
        self.assertFalse(Review.objects.filter(pk=review.pk).exists())
