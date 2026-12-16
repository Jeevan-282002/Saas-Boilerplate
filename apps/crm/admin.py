from django.contrib import admin

from apps.crm.models import (
    Activity,
    Company,
    CRMChatMessage,
    CRMNote,
    CRMSetting,
    CRMTask,
    CustomFieldDefinition,
    Deal,
    Lead,
    PipelineStage,
)

admin.site.register(CRMSetting)
admin.site.register(Company)
admin.site.register(PipelineStage)
admin.site.register(Deal)
admin.site.register(Lead)
admin.site.register(Activity)
admin.site.register(CRMTask)
admin.site.register(CRMNote)
admin.site.register(CustomFieldDefinition)
admin.site.register(CRMChatMessage)
