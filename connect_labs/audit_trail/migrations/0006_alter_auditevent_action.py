from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("audit_trail", "0005_drop_duplicate_user_fk_index"),
    ]

    operations = [
        migrations.AlterField(
            model_name="auditevent",
            name="action",
            field=models.CharField(
                choices=[
                    ("list", "List/query records"),
                    ("read", "Read record"),
                    ("export", "Bulk export/fetch"),
                    ("create", "Create record"),
                    ("update", "Update record"),
                    ("delete", "Delete record"),
                    ("page_view", "Page view"),
                    ("submit", "Form or API submission"),
                    ("error", "Server error"),
                    ("login", "Login"),
                    ("login_failed", "Login failed"),
                    ("logout", "Logout"),
                    ("access_denied", "Access denied"),
                    ("review", "Audit log review"),
                    ("canary", "Pipeline canary"),
                ],
                max_length=20,
            ),
        ),
    ]
