import uuid

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMChatMessage, CRMNote, CRMTask, Deal, Lead
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class CRMChatbotTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="bot_owner_" + uuid.uuid4().hex[:6],
            email="owner@bot.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="bot_member_" + uuid.uuid4().hex[:6],
            email="member@bot.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="bot_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@bot.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="bot-plan-" + uuid.uuid4().hex[:6],
            name="Bot Plan",
            price=29.00,
            usage_limits={"contacts": 20, "companies": 20, "leads": 20, "deals": 20},
        )
        self.tenant = Tenant.objects.create(
            name="Bot Org",
            slug="bot-org-" + uuid.uuid4().hex[:6],
            domain="bot-org.localhost",
            database_alias="default",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        Subscription.objects.create(
            tenant=self.tenant,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )
        Membership.objects.create(user=self.owner, tenant=self.tenant, role=Membership.Role.OWNER)
        Membership.objects.create(user=self.member, tenant=self.tenant, role=Membership.Role.MEMBER)
        Membership.objects.create(user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER)
        self.client = APIClient()

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def _chat(self, message: str):
        return self.client.post(
            "/api/crm/chat/",
            {"message": message},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )

    def test_full_crm_chatbot_lifecycle_and_history(self):
        self.client.force_authenticate(self.member)

        # 1. Create Company
        r1 = self._chat("Add company Orbit Labs domain orbitlabs.io industry SaaS")
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["mutated"])
        self.assertTrue(Company.objects.filter(name="Orbit Labs", domain="orbitlabs.io").exists())

        # 2. Create Contact linked to Company
        r2 = self._chat(
            "Add contact Priya Nair email priya@orbitlabs.io company Orbit Labs phone 9876543210"
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(Contact.objects.filter(email="priya@orbitlabs.io").exists())

        # 3. Create Lead + Convert Lead -> Company + Contact + Deal
        r3 = self._chat(
            "Create lead Arjun Rao from CloudPulse email arjun@cloudpulse.io score 90 value 15k"
        )
        self.assertEqual(r3.status_code, 200)
        self.assertTrue(Lead.objects.filter(email="arjun@cloudpulse.io", score=90).exists())

        r4 = self._chat("Convert lead Arjun Rao")
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(r4.json()["intent"], "convert_lead")
        self.assertTrue(Deal.objects.filter(title__icontains="CloudPulse").exists())

        # 4. Create Deal & Move Stage to Closed Won
        r5 = self._chat(
            "Create deal Orbit Annual License for Orbit Labs amount 22000 stage Proposal"
        )
        self.assertEqual(r5.status_code, 200)
        self.assertEqual(r5.json()["intent"], "create_deal")

        r6 = self._chat("Move deal Orbit Annual License to Closed Won")
        self.assertEqual(r6.status_code, 200)
        won_deal = Deal.objects.get(title="Orbit Annual License")
        self.assertEqual(won_deal.stage.stage_type, "won")

        # 5. Task + Reminder + Complete Task + Activity + Note
        r7 = self._chat("Remind me to call Priya Nair tomorrow")
        self.assertEqual(r7.status_code, 200)
        task_obj = CRMTask.objects.first()
        self.assertIsNotNone(task_obj)

        r8 = self._chat(f"Complete task #{task_obj.pk}")
        self.assertEqual(r8.status_code, 200)
        task_obj.refresh_from_db()
        self.assertEqual(task_obj.status, CRMTask.Status.COMPLETED)

        r9 = self._chat("Log call with Priya Nair: Discussed multi-year SLA")
        self.assertEqual(r9.status_code, 200)
        self.assertEqual(Activity.objects.count(), 1)

        r10 = self._chat("Add note on Orbit Labs: Priority enterprise account")
        self.assertEqual(r10.status_code, 200)
        self.assertEqual(CRMNote.objects.count(), 1)

        # 6. Summary, Reports & Search queries
        summary = self._chat("Show me CRM summary")
        self.assertEqual(summary.status_code, 200)
        self.assertIn("22,000.00", summary.json()["reply"])

        reports = self._chat("Show team performance")
        self.assertEqual(reports.status_code, 200)
        self.assertEqual(reports.json()["intent"], "reports")

        search = self._chat("Find Priya")
        self.assertEqual(search.status_code, 200)
        self.assertGreaterEqual(len(search.json()["cards"]), 1)

        # 6b. Check / Inspect Contact, Company, Typo, Relational & Follow-up Memory
        chk_c = self._chat("check contact Priya")
        self.assertEqual(chk_c.status_code, 200)
        self.assertEqual(chk_c.json()["intent"], "inspect_contact")
        self.assertIn("Priya Nair", chk_c.json()["reply"])
        self.assertIn("Orbit Labs", chk_c.json()["reply"])

        chk_comp = self._chat("check compnay Orbit")
        self.assertEqual(chk_comp.status_code, 200)
        self.assertEqual(chk_comp.json()["intent"], "inspect_company")
        self.assertIn("Orbit Labs", chk_comp.json()["reply"])
        self.assertIn("Orbit Annual License", chk_comp.json()["reply"])

        rel_contacts = self._chat("who works at Orbit Labs")
        self.assertEqual(rel_contacts.status_code, 200)
        self.assertIn("Priya Nair", rel_contacts.json()["reply"])

        rel_deals = self._chat("deals for Orbit Labs")
        self.assertEqual(rel_deals.status_code, 200)
        self.assertIn("Orbit Annual License", rel_deals.json()["reply"])

        # Multi-turn follow-up context ("his/her" / implicit note)
        self._chat("check contact Priya Nair")
        follow_note = self._chat("add note: Sent pricing PDF")
        self.assertEqual(follow_note.status_code, 200)
        self.assertEqual(follow_note.json()["intent"], "add_note")
        self.assertTrue(CRMNote.objects.filter(content="Sent pricing PDF").exists())

        follow_deals = self._chat("what company does she work for?")
        self.assertEqual(follow_deals.status_code, 200)
        self.assertIn("Orbit Labs", follow_deals.json()["reply"])

        # Update contact via copilot
        upd = self._chat("update contact Priya Nair title VP Engineering")
        self.assertEqual(upd.status_code, 200)
        self.assertTrue(upd.json()["mutated"])
        self.assertEqual(
            Contact.objects.get(email="priya@orbitlabs.io").job_title,
            "VP Engineering",
        )

        last_act = self._chat("show last activity")
        self.assertEqual(last_act.status_code, 200)
        self.assertEqual(last_act.json()["intent"], "list_activities")
        self.assertIn("SLA", last_act.json()["reply"])

        top_deal = self._chat("biggest deal")
        self.assertEqual(top_deal.status_code, 200)
        self.assertEqual(top_deal.json()["intent"], "inspect_deal")
        self.assertIn("22,000.00", top_deal.json()["reply"])

        greet = self._chat("hello")
        self.assertEqual(greet.status_code, 200)
        self.assertEqual(greet.json()["intent"], "greeting")

        thanks = self._chat("thanks!")
        self.assertEqual(thanks.status_code, 200)
        self.assertEqual(thanks.json()["intent"], "small_talk")

        prio = self._chat("what should I do next?")
        self.assertEqual(prio.status_code, 200)
        self.assertEqual(prio.json()["intent"], "priorities")

        miss = self._chat("check contact NonExistentPerson")
        self.assertEqual(miss.status_code, 200)
        self.assertEqual(miss.json()["intent"], "search_empty")
        self.assertGreaterEqual(len(miss.json()["cards"]), 1)

        # 7. Persistent chat history + Clear
        hist = self.client.get("/api/crm/chat/history/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(hist.status_code, 200)
        self.assertGreaterEqual(len(hist.json()["messages"]), 20)

        cleared = self.client.delete(
            "/api/crm/chat/history/", HTTP_X_ORGANIZATION=self.tenant.slug
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(CRMChatMessage.objects.filter(user_id=self.member.pk).count(), 0)

    def test_viewer_can_query_but_cannot_mutate_via_chatbot(self):
        Company.objects.create(name="ReadOnly Co", owner_id=self.owner.pk)
        self.client.force_authenticate(self.viewer)

        read_resp = self._chat("Show me CRM summary")
        self.assertEqual(read_resp.status_code, 200)
        self.assertEqual(read_resp.json()["intent"], "dashboard_summary")

        blocked = self._chat("Add company Hacked Corp domain hacked.io")
        self.assertEqual(blocked.status_code, 200)
        self.assertEqual(blocked.json()["intent"], "rbac_blocked")
        self.assertFalse(blocked.json()["mutated"])
        self.assertFalse(Company.objects.filter(name="Hacked Corp").exists())
