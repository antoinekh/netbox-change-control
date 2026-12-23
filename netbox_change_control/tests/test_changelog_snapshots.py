"""
A write the plugin makes in a request records, in the changelog, the object as it was before.

NetBox takes the pre-change data from a snapshot the writer takes first. Without one, NetBox reads
the object again from the database and logs a warning on every write; from 4.7.7, its own test
classes fail on that warning.
"""

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange
from django.contrib.contenttypes.models import ContentType
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from netbox_branching.models import Branch, ChangeDiff

from netbox_change_control.choices import (
    ChangeRequestStatusChoices,
    MergeCheckStatusChoices,
    ReviewDecisionChoices,
)
from netbox_change_control.models import ChangeComment, ChangeRequest, MergeCheck, Review
from netbox_change_control.tests.base import ChangeControlTestCase, grant, make_diff


class WritesRecordThePreviousStateTest(ChangeControlTestCase):
    branch_prefix = 'snapshot'

    def setUp(self):
        super().setUp()
        self.client = Client()
        self.client.force_login(self.reviewer)
        grant(self.reviewer, ['view', 'abandon'], ChangeRequest)
        grant(self.reviewer, ['add'], Review)
        grant(self.reviewer, ['view', 'change'], ChangeComment)
        grant(self.reviewer, ['view', 'change'], MergeCheck)
        grant(self.reviewer, ['view'], Branch, ChangeDiff)

    def _post(self, name, pk, data=None):
        self.client.post(reverse(f'plugins:netbox_change_control:{name}', args=[pk]), data or {})

    def _first_update_since(self, obj, last_pk):
        return (
            ObjectChange.objects.filter(
                pk__gt=last_pk,
                changed_object_type=ContentType.objects.get_for_model(obj),
                changed_object_id=obj.pk,
                action=ObjectChangeActionChoices.ACTION_UPDATE,
            )
            .order_by('pk')
            .first()
        )

    def test_each_write_records_the_previous_state(self):
        diff = make_diff(self.branch)
        thread = ChangeComment.objects.create(change_request=self.cr, change_diff=diff, author=self.requester, text='a')
        review = Review.objects.create(
            change_request=self.cr, reviewer=self.reviewer, decision=ReviewDecisionChoices.COMMENT, comment='Later.'
        )
        check = MergeCheck.objects.get(change_request=self.cr, name='has-changes')

        def rerun_a_check_that_moves():
            MergeCheck.objects.filter(pk=check.pk).update(status=MergeCheckStatusChoices.FAILURE)
            self._post('changerequest_run_checks', self.cr.pk)

        # The status move comes last: a finished request takes no review, comment or check.
        cases = [
            (
                'a restated review',
                review,
                'decision',
                ReviewDecisionChoices.COMMENT,
                lambda: self._post(
                    'changerequest_review',
                    self.cr.pk,
                    {'decision': ReviewDecisionChoices.APPROVE, 'branch_state': timezone.now().isoformat()},
                ),
            ),
            (
                'a resolved thread',
                thread,
                'resolved',
                False,
                lambda: self._post('changecomment_resolve', thread.pk, {'resolved': 'true'}),
            ),
            ('a check result', check, 'status', MergeCheckStatusChoices.FAILURE, rerun_a_check_that_moves),
            (
                'a status move',
                self.cr,
                'status',
                ChangeRequestStatusChoices.APPROVED,
                lambda: self._post('changerequest_abandon', self.cr.pk),
            ),
        ]
        for label, obj, field, before, write in cases:
            with self.subTest(label):
                last_pk = ObjectChange.objects.order_by('-pk').values_list('pk', flat=True).first() or 0

                with self.assertNoLogs('netbox.models.features', 'WARNING'):
                    write()

                change = self._first_update_since(obj, last_pk)
                self.assertIsNotNone(change)
                self.assertEqual((change.prechange_data or {}).get(field), before)
