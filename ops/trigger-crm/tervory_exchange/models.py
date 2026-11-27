from django.db import models


class ImportWrite(models.Model):
    org_id = models.UUIDField()
    tenant_id = models.UUIDField()
    import_id = models.UUIDField()
    row_number = models.PositiveBigIntegerField()
    resource = models.CharField(max_length=32)
    digest = models.CharField(max_length=64)
    record_id = models.UUIDField(null=True)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    undone = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["org_id", "tenant_id", "import_id", "row_number"],
                name="tervory_crm_import_row",
            )
        ]
