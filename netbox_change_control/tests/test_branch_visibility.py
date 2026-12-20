"""
The plugin shows the diffs of a branch only to a user who may see that branch.

netbox-branching 1.3 hides a branch outside the user's view constraints, with its diffs. The
record of a merge is the plugin's own and outlives the branch, so it needs only the diff
permission.
"""

from django.test import Client
from django.urls import reverse
from netbox_branching.models import Branch, ChangeDiff
from netbox_branching.signals import post_merge
from users.models import User

from netbox_change_control.models import ChangeComment, ChangeRequest, ChangeRequestPolicy, Policy
from netbox_change_control.tests.base import ChangeControlTestCase, approve, grant, make_diff


class BranchVisibilityTest(ChangeControlTestCase):
    branch_prefix = 'visibility'

    def setUp(self):
        super().setUp()
        self.me = User.objects.create(username='scoped')
        grant(self.me, ['view'], ChangeRequest)
        grant(self.me, ['view'], ChangeDiff)
        grant(self.me, ['add'], ChangeComment)
        grant(self.me, ['view'], Branch, constraints={'owner': '$user'})
        self.client = Client()
        self.client.force_login(self.me)
        # A diff takes its name from the object it changes, so the name marks the diff on a page.
        self.changed = Policy.objects.create(name='secret-object')

    def _request(self, owner, merged):
        branch = Branch.objects.create(name=f'visibility-{Branch.objects.count()}', owner=owner)
        change_request = ChangeRequest.objects.create(branch=branch, title='T', requester=owner)
        ChangeRequestPolicy.objects.create(change_request=change_request, policy=self.policy)
        diff = make_diff(
            branch,
            object_id=self.changed.pk,
            original={'status': 'active'},
            modified={'status': 'planned'},
            current={'status': 'retired'},
        )
        if merged:
            change_request.submit()
            approve(change_request, self.reviewer)
            post_merge.send(sender=Branch, branch=branch, user=owner)
        return change_request, diff

    def _comments(self, change_request, diff):
        """
        Post one comment through the interface and one through the REST API; return how many landed.
        """
        self.client.post(
            reverse('plugins:netbox_change_control:changerequest_add_comment', args=[change_request.pk]),
            {'change_diff': diff.pk, 'text': 'From the page.'},
        )
        self.client.post(
            reverse('plugins-api:netbox_change_control-api:changecomment-list'),
            {'change_request': change_request.pk, 'change_diff': diff.pk, 'text': 'From the API.'},
            content_type='application/json',
        )
        return ChangeComment.objects.filter(change_request=change_request).count()

    def test_the_diffs_follow_the_branch_view_constraint(self):
        cases = (
            # (case, branch owner is the user, merged, diffs shown)
            ('a branch the user owns', True, False, True),
            ('a branch of another user', False, False, False),
            ('the merge record of a branch of another user', False, True, True),
        )
        for case, owned, merged, shown in cases:
            with self.subTest(case):
                change_request, diff = self._request(self.me if owned else self.requester, merged)

                tab = self.client.get(
                    reverse('plugins:netbox_change_control:changerequest_changes', args=[change_request.pk])
                )
                self.assertEqual('secret-object' in tab.content.decode(), shown)

                if not merged:
                    page = self.client.get(change_request.get_absolute_url()).content.decode()
                    self.assertEqual('secret-object' in page, shown)
                    self.assertEqual(self._comments(change_request, diff), 2 if shown else 0)
