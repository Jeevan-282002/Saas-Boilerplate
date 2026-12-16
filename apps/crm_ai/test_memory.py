import uuid
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMChatMessage, CRMNote
from apps.crm_ai.models import AIExecutionLog, CustomerMemoryEntry
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(
    ALLOW_DEFAULT_TENANT=True,
    ALLOWED_HOSTS=["testserver", "localhost"],
    AI_PROVIDER_MODE="mock",
)
class CustomerMemoryEngineTests(TestCase):
    databases = "__all__"

    def setUp(self):
        cache.clear()
        self.member = User.objects.create_user(
            username="mem_member_" + uuid.uuid4().hex[:6],
            email="member@mem.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="mem_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@mem.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="mem-plan-" + uuid.uuid4().hex[:6],
            name="Memory Plan",
            price=49.00,
        )
        self.tenant = Tenant.objects.create(
            name="Memory Org",
            slug="mem-org-" + uuid.uuid4().hex[:6],
            domain="mem-org.localhost",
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
        Membership.objects.create(user=self.member, tenant=self.tenant, role=Membership.Role.MEMBER)
        Membership.objects.create(user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER)
        self.client = APIClient()

        self.company = Company.objects.create(name="Nimbus Cloud", owner_id=self.member.pk)
        self.contact = Contact.objects.create(
            first_name="Liam",
            last_name="VP",
            email="liam@nimbus.io",
            company_profile=self.company,
            owner_id=self.member.pk,
        )
        CRMNote.objects.create(
            content="Customer requested SOC2 Type II compliance report before Q4 renewal.",
            company=self.company,
            author_id=self.member.pk,
        )
        Activity.objects.create(
            activity_type=Activity.ActivityType.MEETING,
            subject="Pricing Review",
            description="Discussed annual seat discount and SSO rollout.",
            outcome="Needs legal review",
            company=self.company,
            contact=self.contact,
            owner_id=self.member.pk,
        )

    def test_memory_sync_semantic_search_context_and_chat_summary(self):
        self.client.force_authenticate(self.viewer)
        r_v = self.client.post(
            "/api/crm/ai/memory/index/",
            {"entity_type": "company", "entity_id": self.company.pk, "sync_entity": True},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_v.status_code, 403)

        self.client.force_authenticate(self.member)
        r_sync = self.client.post(
            "/api/crm/ai/memory/index/",
            {"entity_type": "company", "entity_id": self.company.pk, "sync_entity": True},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_sync.status_code, 200)
        self.assertEqual(r_sync.data["indexed"], 2)
        entry = CustomerMemoryEntry.objects.first()
        self.assertEqual(entry.embedding_dim, 64)

        # Viewer can perform semantic search & contextual retrieval
        self.client.force_authenticate(self.viewer)
        r_search = self.client.post(
            "/api/crm/ai/memory/search/",
            {
                "query": "SOC2 compliance renewal",
                "entity_type": "company",
                "entity_id": self.company.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_search.status_code, 200)
        self.assertGreaterEqual(len(r_search.data["results"]), 1)
        self.assertIn("SOC2", r_search.data["results"][0]["content"])

        r_ctx = self.client.get(
            f"/api/crm/ai/memory/context/?entity_type=company&entity_id={self.company.pk}&q=What+about+SOC2",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(r_ctx.status_code, 200)
        self.assertIn("SOC2", r_ctx.data["contextual_answer"])

        # Chat summary compaction
        CRMChatMessage.objects.create(
            user_id=self.member.pk,
            role=CRMChatMessage.Role.USER,
            content="Check Nimbus Cloud compliance status",
        )
        CRMChatMessage.objects.create(
            user_id=self.member.pk,
            role=CRMChatMessage.Role.ASSISTANT,
            content="Nimbus Cloud requested SOC2 Type II report.",
        )
        self.client.force_authenticate(self.member)
        r_sum = self.client.post(
            "/api/crm/ai/memory/summarize-chat/",
            {"entity_type": "company", "entity_id": self.company.pk},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_sum.status_code, 200)
        self.assertEqual(r_sum.data["message_count"], 2)
        self.assertTrue(
            CustomerMemoryEntry.objects.filter(
                source_type=CustomerMemoryEntry.SourceType.CHAT
            ).exists()
        )

        # Irrelevant query returns empty instead of fabricated context
        r_irr = self.client.post(
            "/api/crm/ai/memory/search/",
            {"query": "quantum gravity astrophysics"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_irr.status_code, 200)
        self.assertEqual(len(r_irr.data["results"]), 0)

        r_irr_ctx = self.client.get(
            f"/api/crm/ai/memory/context/?entity_type=company&entity_id={self.company.pk}&q=quantum+gravity",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(r_irr_ctx.status_code, 200)
        self.assertIn("No relevant historical memories found", r_irr_ctx.data["contextual_answer"])

    @override_settings(
        AI_PROVIDER_MODE="live",
        GEMINI_API_KEY="fake-emb-key",
        GEMINI_EMBEDDING_DIM=768,
        GEMINI_MAX_RETRIES=1,
    )
    @patch("google.genai.Client")
    def test_live_embedding_dimensions_retry_and_reindex_migration(self, mock_client_cls):
        from apps.crm_ai.memory import check_pgvector_support, reindex_tenant_memories

        # Legacy 64-dim mock memory present prior to upgrading to live 768-dim embeddings
        legacy = CustomerMemoryEntry.objects.create(
            entity_type="company",
            entity_id=self.company.pk,
            company=self.company,
            source_type=CustomerMemoryEntry.SourceType.MANUAL,
            content_hash="legacy-hash-1",
            title="Legacy Compliance Note",
            content="Nimbus Cloud requires SOC2 Type II audit export.",
            embedding=[0.1] * 64,
            embedding_dim=64,
            embedding_model="gemini-embedding-001",
            created_by_id=self.member.pk,
        )

        # First call fails once then retries and succeeds with a 768-dim vector
        vec_768 = [0.01] * 768
        vec_768[0] = 0.9
        emb_resp = MagicMock()
        emb_resp.embeddings = [MagicMock(values=vec_768, statistics=MagicMock(token_count=14))]
        emb_resp.usage_metadata = None
        mock_client = MagicMock()
        mock_client.models.embed_content.side_effect = [
            RuntimeError("transient 503"),
            emb_resp,
            emb_resp,
        ]
        mock_client_cls.return_value = mock_client

        # Dry run detects candidate legacy record safely without mutating DB
        dry = reindex_tenant_memories(self.tenant, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["candidates"], 1)
        self.assertEqual(dry["target_dim"], 768)

        # Execute migration/reindex (retries attempt 0 -> succeeds attempt 1)
        res = reindex_tenant_memories(self.tenant, dry_run=False, user=self.member)
        self.assertEqual(res["reindexed"], 1)
        self.assertEqual(res["failed"], 0)
        legacy.refresh_from_db()
        self.assertEqual(legacy.embedding_dim, 768)
        self.assertEqual(len(legacy.embedding), 768)

        # Verify EmbedContentConfig requested 768 dims and live search finds the entry
        call_cfg = mock_client.models.embed_content.call_args.kwargs["config"]
        self.assertEqual(call_cfg.output_dimensionality, 768)

        self.client.force_authenticate(self.viewer)
        r_search = self.client.post(
            "/api/crm/ai/memory/search/",
            {"query": "SOC2 Type II audit export", "entity_type": "company"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_search.status_code, 200)
        self.assertEqual(len(r_search.data["results"]), 1)
        self.assertEqual(r_search.data["results"][0]["embedding_dim"], 768)
        self.assertFalse(r_search.data["results"][0]["dim_mismatch"])
        self.assertEqual(check_pgvector_support("default")["search_backend"], "python_cosine")

        # Dense 768-dim vectors use calibrated 0.65 threshold to filter ~0.50 unrelated hits
        q_orth = [0.0] * 768
        q_orth[0] = 0.50
        q_orth[1] = (1.0 - 0.50**2) ** 0.5
        orth_resp = MagicMock()
        orth_resp.embeddings = [MagicMock(values=q_orth, statistics=MagicMock(token_count=6))]
        orth_resp.usage_metadata = None
        mock_client.models.embed_content.side_effect = [orth_resp]
        r_noise = self.client.post(
            "/api/crm/ai/memory/search/",
            {"query": "unrelated physics topic"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_noise.status_code, 200)
        self.assertEqual(len(r_noise.data["results"]), 0)

    @override_settings(
        AI_PROVIDER_MODE="live",
        GEMINI_API_KEY="fake-emb-key",
        GEMINI_MAX_RETRIES=0,
    )
    @patch("google.genai.Client")
    def test_live_empty_embedding_fails_instead_of_mock_confusion(self, mock_client_cls):
        from apps.crm_ai.gateway import AIServiceError, GeminiGateway

        empty_resp = MagicMock()
        empty_resp.embeddings = []
        mock_client = MagicMock()
        mock_client.models.embed_content.return_value = empty_resp
        mock_client_cls.return_value = mock_client

        gw = GeminiGateway(self.tenant, user=self.member)
        with self.assertRaises(AIServiceError):
            gw.embed_text("Should not pretend deterministic embedding is live")
        log_obj = AIExecutionLog.objects.order_by("-id").first()
        self.assertEqual(log_obj.status, AIExecutionLog.Status.ERROR)
        self.assertEqual(log_obj.provider_mode, "live")
