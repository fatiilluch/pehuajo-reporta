from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, router, transaction
from django.db.models import Q
from django.utils import timezone

from .geography import is_within_pehuajo_boundary


class ReportQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if "status" in kwargs:
            raise ValueError(
                "Los cambios de estado deben guardarse en instancias de Report."
            )
        return super().update(**kwargs)


class Report(models.Model):
    class Category(models.TextChoices):
        POTHOLE = "pothole", "Bache"
        LIGHTING = "lighting", "Alumbrado"
        WASTE = "waste", "Residuos"
        SIDEWALK = "sidewalk", "Vereda"
        OTHER = "other", "Otro"

    class Status(models.TextChoices):
        RECEIVED = "received", "Recibido"
        IN_PROGRESS = "in_progress", "En curso"
        RESOLVED = "resolved", "Resuelto"

    class ReviewStatus(models.TextChoices):
        PENDING = "pending", "Pendiente de revisión"
        PENDING_EMAIL = "pending_email", "Pendiente de confirmar email"
        APPROVED = "approved", "Aprobado para publicar"
        REJECTED = "rejected", "Rechazado"

    class LocationValidationStatus(models.TextChoices):
        NOT_CHECKED = "not_checked", "Sin verificar"
        INSIDE = "inside", "Dentro del partido"
        OUTSIDE = "outside", "Fuera del partido"

    contact_name = models.CharField("nombre de contacto", max_length=120, blank=True)
    contact_email = models.EmailField("email de contacto", blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="enviado por",
        related_name="submitted_reports",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    category = models.CharField("categoría", max_length=20, choices=Category.choices)
    description = models.TextField("descripción")
    latitude = models.DecimalField(
        "latitud",
        max_digits=8,
        decimal_places=6,
        validators=[MinValueValidator(-90), MaxValueValidator(90)],
    )
    longitude = models.DecimalField(
        "longitud",
        max_digits=9,
        decimal_places=6,
        validators=[MinValueValidator(-180), MaxValueValidator(180)],
    )
    location_address = models.CharField("dirección aproximada", max_length=300, blank=True)
    location_validation_status = models.CharField(
        "validación geográfica",
        max_length=20,
        choices=LocationValidationStatus.choices,
        default=LocationValidationStatus.NOT_CHECKED,
    )
    photo = models.ImageField("foto", upload_to="reports/%Y/%m/", blank=True)
    email_verified = models.BooleanField("email confirmado", default=False)
    status = models.CharField(
        "estado",
        max_length=20,
        choices=Status.choices,
        default=Status.RECEIVED,
    )
    review_status = models.CharField(
        "revisión",
        max_length=20,
        choices=ReviewStatus.choices,
        default=ReviewStatus.PENDING,
    )
    created_at = models.DateTimeField("creado", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado", auto_now=True)

    objects = ReportQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(contact_name__gt="") | Q(contact_email__gt=""),
                name="reports_report_has_contact",
            )
        ]
        verbose_name = "reporte"
        verbose_name_plural = "reportes"

    def clean(self):
        super().clean()
        if not (self.contact_name or "").strip() and not (self.contact_email or "").strip():
            raise ValidationError("Ingresá al menos un nombre o un email de contacto.")
        if (
            self.review_status == self.ReviewStatus.APPROVED
            and self.contact_email
            and not self.email_verified
        ):
            raise ValidationError("No se puede publicar un reporte con email sin confirmar.")

    def __str__(self):
        return f"{self.get_category_display()} - {self.get_status_display()}"

    def validate_location(self):
        is_inside = is_within_pehuajo_boundary(self.latitude, self.longitude)
        self.location_validation_status = (
            self.LocationValidationStatus.INSIDE
            if is_inside
            else self.LocationValidationStatus.OUTSIDE
        )
        return self.location_validation_status

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        is_new = self._state.adding
        update_fields = kwargs.get("update_fields")

        with transaction.atomic(using=using):
            previous_status = None
            previous_location = None
            if not is_new:
                previous_values = (
                    type(self).objects.using(using)
                    .values_list(
                        "status",
                        "latitude",
                        "longitude",
                        "location_validation_status",
                    )
                    .get(pk=self.pk)
                )
                previous_status = previous_values[0]
                previous_location = previous_values[1:]

            location_fields_will_be_saved = (
                update_fields is None
                or bool({"latitude", "longitude"}.intersection(update_fields))
            )
            location_changed = is_new or (
                previous_location is not None
                and previous_location[:2] != (self.latitude, self.longitude)
            )
            was_not_checked = (
                previous_location is not None
                and previous_location[2] == self.LocationValidationStatus.NOT_CHECKED
            )
            if is_new or (
                location_fields_will_be_saved and (location_changed or was_not_checked)
            ):
                self.validate_location()
                if update_fields is not None:
                    kwargs["update_fields"] = set(update_fields) | {
                        "location_validation_status"
                    }

            super().save(*args, **kwargs)

            status_was_saved = update_fields is None or "status" in update_fields
            if is_new:
                ReportStatusEvent.objects.using(using).create(
                    report_id=self.pk,
                    status=self.status,
                    changed_at=self.created_at,
                    is_baseline=True,
                )
            elif status_was_saved and previous_status != self.status:
                ReportStatusEvent.objects.using(using).create(
                    report_id=self.pk,
                    previous_status=previous_status,
                    status=self.status,
                    changed_at=timezone.now(),
                )


class PendingAccountVerification(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pending_email_verification",
    )
    created_at = models.DateTimeField(auto_now_add=True)


class ReportStatusEvent(models.Model):
    report = models.ForeignKey(
        Report,
        verbose_name="reporte",
        related_name="status_events",
        on_delete=models.CASCADE,
    )
    previous_status = models.CharField(
        "estado anterior",
        max_length=20,
        choices=Report.Status.choices,
        blank=True,
    )
    status = models.CharField(
        "estado",
        max_length=20,
        choices=Report.Status.choices,
    )
    changed_at = models.DateTimeField("fecha del cambio", default=timezone.now)
    is_baseline = models.BooleanField("estado inicial o punto de partida", default=False)

    class Meta:
        ordering = ["changed_at", "pk"]
        verbose_name = "evento de estado"
        verbose_name_plural = "historial de estados"

    def __str__(self):
        return f"{self.report} - {self.get_status_display()} ({self.changed_at})"
