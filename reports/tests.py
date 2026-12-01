import json
import re
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from config.settings import _get_or_create_development_secret_key
from .models import PendingAccountVerification, Report
from .views import _intersection_streets, _segment_intersection


class ReportModelTests(TestCase):
    def setUp(self):
        self.report = Report(
            contact_name="Ana",
            category=Report.Category.POTHOLE,
            description="Hay un bache en la esquina.",
            latitude="-35.836000",
            longitude="-61.870000",
        )

    def test_new_report_is_private_and_received_by_default(self):
        self.report.full_clean()
        self.report.save()

        self.assertEqual(self.report.status, Report.Status.RECEIVED)
        self.assertEqual(self.report.review_status, Report.ReviewStatus.PENDING)
        self.assertEqual(
            self.report.location_validation_status,
            Report.LocationValidationStatus.INSIDE,
        )
        event = self.report.status_events.get()
        self.assertEqual(event.status, Report.Status.RECEIVED)
        self.assertEqual(event.previous_status, "")
        self.assertTrue(event.is_baseline)
        self.assertEqual(event.changed_at, self.report.created_at)

    def test_outside_location_is_saved_and_flagged(self):
        report = Report(
            contact_name="Ana",
            category=Report.Category.POTHOLE,
            description="Ubicación fuera del partido.",
            latitude="-34.603600",
            longitude="-58.381600",
        )

        report.save()

        self.assertIsNotNone(report.pk)
        self.assertEqual(
            report.location_validation_status,
            Report.LocationValidationStatus.OUTSIDE,
        )

    def test_location_on_boundary_is_included(self):
        self.report.latitude = "-35.537384"
        self.report.longitude = "-61.724739"

        self.report.save()

        self.assertEqual(
            self.report.location_validation_status,
            Report.LocationValidationStatus.INSIDE,
        )

    def test_status_changes_create_timestamped_events(self):
        self.report.save()
        self.report.status = Report.Status.IN_PROGRESS
        self.report.save()

        events = list(self.report.status_events.order_by("changed_at", "pk"))
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1].previous_status, Report.Status.RECEIVED)
        self.assertEqual(events[1].status, Report.Status.IN_PROGRESS)
        self.assertFalse(events[1].is_baseline)
        self.assertIsNotNone(events[1].changed_at)

    def test_saving_without_status_in_update_fields_does_not_create_event(self):
        self.report.save()
        self.report.status = Report.Status.IN_PROGRESS
        self.report.description = "Descripción actualizada."
        self.report.save(update_fields=("description",))

        self.assertEqual(self.report.status_events.count(), 1)
        self.assertEqual(
            Report.objects.get(pk=self.report.pk).status, Report.Status.RECEIVED
        )

    def test_queryset_update_cannot_bypass_status_history(self):
        self.report.save()

        with self.assertRaisesMessage(
            ValueError, "Los cambios de estado deben guardarse en instancias de Report."
        ):
            Report.objects.filter(pk=self.report.pk).update(
                status=Report.Status.IN_PROGRESS
            )

    def test_report_requires_a_name_or_email(self):
        self.report.contact_name = ""

        with self.assertRaises(ValidationError):
            self.report.full_clean()

    def test_report_can_use_email_without_name(self):
        self.report.contact_name = ""
        self.report.contact_email = "ana@example.com"

        self.report.full_clean()

    def test_latitude_must_be_within_geographic_bounds(self):
        self.report.latitude = "91.000000"

        with self.assertRaises(ValidationError):
            self.report.full_clean()


class PublicReportFormTests(TestCase):
    def setUp(self):
        self.url = reverse("reports:create")
        self.valid_data = {
            "contact_name": "Ana",
            "contact_email": "",
            "category": Report.Category.POTHOLE,
            "description": "Hay un bache en la esquina.",
            "latitude": "-35.836000",
            "longitude": "-61.870000",
            "location_address": "San Martín 123, Pehuajó",
        }

    def test_homepage_offers_report_and_map_options(self):
        response = self.client.get(reverse("reports:home"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/base.html")
        self.assertContains(response, "Enviar un reporte")
        self.assertContains(response, "Ver reportes existentes")
        self.assertContains(response, reverse("reports:create"))
        self.assertContains(response, reverse("reports:map"))

    def test_form_is_available(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/base.html")
        self.assertContains(response, "Reportá un problema")
        self.assertTrue(response.context["form"]["latitude"].is_hidden)
        self.assertTrue(response.context["form"]["longitude"].is_hidden)
        self.assertTrue(response.context["form"]["location_address"].is_hidden)
        self.assertNotContains(response, "Latitud")
        self.assertNotContains(response, "Longitud")
        self.assertContains(response, "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
        self.assertNotContains(response, "{s}.tile.openstreetmap.org")

    def test_thank_you_page_uses_saved_theme_preference(self):
        response = self.client.get(reverse("reports:thank_you"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/base.html")
        self.assertContains(response, "localStorage.getItem(key)")
        self.assertContains(response, ':root[data-theme="dark"]')

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_valid_submission_creates_pending_report_and_redirects(self):
        response = self.client.post(self.url, self.valid_data)

        self.assertRedirects(response, reverse("reports:thank_you"))
        report = Report.objects.get()
        self.assertEqual(report.review_status, Report.ReviewStatus.PENDING)
        self.assertEqual(report.status, Report.Status.RECEIVED)
        self.assertEqual(report.location_address, "San Martín 123, Pehuajó")

    def test_submission_requires_map_location(self):
        data = {
            key: value
            for key, value in self.valid_data.items()
            if key not in {"latitude", "longitude"}
        }

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Report.objects.count(), 0)
        self.assertContains(
            response,
            "Marcá la ubicación en el mapa o elegí una dirección antes de enviar.",
        )

    def test_submission_requires_name_or_email(self):
        response = self.client.post(
            self.url,
            {**self.valid_data, "contact_name": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Report.objects.count(), 0)
        self.assertContains(response, "Ingresá al menos un nombre o un email.")

    def test_submission_rejects_invalid_coordinates(self):
        response = self.client.post(
            self.url,
            {**self.valid_data, "latitude": "91"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Report.objects.count(), 0)

    def test_submission_outside_pehuajo_is_saved_for_review(self):
        response = self.client.post(
            self.url,
            {
                **self.valid_data,
                "latitude": "-34.603600",
                "longitude": "-58.381600",
            },
        )

        self.assertRedirects(response, reverse("reports:thank_you"))
        report = Report.objects.get()
        self.assertEqual(
            report.location_validation_status,
            Report.LocationValidationStatus.OUTSIDE,
        )
        self.assertEqual(report.review_status, Report.ReviewStatus.PENDING)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        REPORT_NOTIFICATION_EMAILS=("equipo@example.com",),
    )
    def test_email_report_requires_confirmation_before_team_review(self):
        response = self.client.post(
            self.url,
            {**self.valid_data, "contact_email": "ana@example.com"},
        )

        report = Report.objects.get()
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/thank_you.html")
        self.assertEqual(report.review_status, Report.ReviewStatus.PENDING_EMAIL)
        self.assertFalse(report.email_verified)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("ana@example.com", mail.outbox[0].to)

        token = re.search(r"/verificar-email/([^/\s]+)", mail.outbox[0].body).group(1)
        confirm_url = reverse("reports:verify_email", args=[token])
        self.client.get(confirm_url)
        report.refresh_from_db()
        self.assertFalse(report.email_verified)

        response = self.client.post(confirm_url)
        report.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/base.html")
        self.assertTrue(report.email_verified)
        self.assertEqual(report.review_status, Report.ReviewStatus.PENDING)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ["equipo@example.com"])
        self.assertIn("Ana", mail.outbox[1].body)
        self.assertContains(response, "localStorage.getItem(key)")
        self.assertContains(response, ':root[data-theme="dark"]')
        self.assertContains(response, "class=\"theme-toggle\"")

        self.client.post(confirm_url)
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        REPORT_NOTIFICATION_EMAILS=("equipo@example.com",),
    )
    def test_authenticated_report_uses_verified_account_contact_without_confirmation(self):
        user = get_user_model().objects.create_user(
            username="vecina",
            password="test-password",
            email="vecina@example.com",
            first_name="Ana",
            last_name="Pérez",
        )
        self.client.force_login(user)

        get_response = self.client.get(self.url)
        response = self.client.post(
            self.url,
            {
                **self.valid_data,
                "contact_name": "Nombre manipulado",
                "contact_email": "otra@example.com",
            },
        )

        report = Report.objects.get()
        self.assertTrue(get_response.context["form"]["contact_name"].field.disabled)
        self.assertTrue(get_response.context["form"]["contact_email"].field.disabled)
        self.assertRedirects(response, reverse("reports:thank_you"))
        self.assertEqual(report.contact_name, "Ana Pérez")
        self.assertEqual(report.contact_email, "vecina@example.com")
        self.assertTrue(report.email_verified)
        self.assertEqual(report.review_status, Report.ReviewStatus.PENDING)
        self.assertEqual(report.submitted_by, user)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["equipo@example.com"])

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        REPORT_NOTIFICATION_EMAILS=("equipo@example.com",),
    )
    def test_report_without_email_notifies_team_immediately(self):
        response = self.client.post(self.url, self.valid_data)

        self.assertRedirects(response, reverse("reports:thank_you"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["equipo@example.com"])
        self.assertIn("Hay un bache en la esquina.", mail.outbox[0].body)


class AccountLoginTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="vecina",
            password="test-password",
        )
        self.admin = user_model.objects.create_superuser(
            username="equipo",
            email="equipo@example.com",
            password="test-password",
        )
        self.login_url = reverse("reports:login")

    def test_anonymous_header_offers_login(self):
        response = self.client.get(reverse("reports:home"))

        self.assertContains(response, reverse("reports:login"))
        self.assertContains(response, "Ingresar")
        self.assertContains(response, 'title="No iniciaste sesión"')

    @override_settings(GOOGLE_OAUTH_ENABLED=False)
    def test_google_login_option_is_hidden_until_oauth_is_configured(self):
        response = self.client.get(self.login_url)

        self.assertNotContains(response, "Continuar con Google")

    @override_settings(
        GOOGLE_OAUTH_ENABLED=True,
        SOCIALACCOUNT_PROVIDERS={
            "google": {"APP": {"client_id": "test-client", "secret": "test-secret", "key": ""}}
        },
    )
    def test_google_login_option_appears_when_oauth_is_configured(self):
        response = self.client.get(self.login_url)

        self.assertContains(response, "Continuar con Google")
        self.assertContains(
            response,
            '<form class="google-login-form" method="post" action="/accounts/google/login/">',
        )
        self.assertEqual(reverse("google_login"), "/accounts/google/login/")

    def test_authenticated_home_greets_user_and_links_to_own_reports(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("reports:home"))

        self.assertContains(response, "¡Hola, vecina!")
        self.assertContains(response, reverse("reports:my_reports"))
        self.assertContains(response, "Mis reportes")

    def test_regular_user_login_redirects_to_public_home(self):
        response = self.client.post(
            self.login_url,
            {"username": "vecina", "password": "test-password", "next": "/admin/"},
        )

        self.assertRedirects(response, reverse("reports:home"))
        home_response = self.client.get(reverse("reports:home"))
        self.assertNotContains(home_response, "Ingresar")
        self.assertContains(home_response, "Cerrar sesión")
        self.assertContains(home_response, 'aria-label="Cerrar sesión de vecina"')

    def test_staff_login_redirects_to_admin(self):
        response = self.client.post(
            self.login_url,
            {"username": "equipo", "password": "test-password"},
        )

        self.assertRedirects(response, reverse("admin:index"))

    def test_regular_user_cannot_open_admin(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])

    def test_logout_requires_post_and_clears_session(self):
        self.client.force_login(self.user)
        logout_url = reverse("reports:logout")

        get_response = self.client.get(logout_url)
        post_response = self.client.post(logout_url)

        self.assertEqual(get_response.status_code, 405)
        self.assertRedirects(post_response, reverse("reports:home"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_sessions_expire_after_thirty_minutes_of_inactivity(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 30 * 60)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.client.force_login(self.user)

        response = self.client.get(reverse("reports:home"))
        refreshed_response = self.client.get(reverse("reports:home"))

        self.assertEqual(
            response.cookies[settings.SESSION_COOKIE_NAME]["max-age"],
            30 * 60,
        )
        self.assertEqual(refreshed_response.context["user"], self.user)

    def test_development_secret_key_is_stable_between_server_starts(self):
        with TemporaryDirectory() as directory:
            secret_path = Path(directory) / ".django_secret_key"

            first_key = _get_or_create_development_secret_key(secret_path)
            second_key = _get_or_create_development_secret_key(secret_path)

        self.assertEqual(first_key, second_key)


class AccountRegistrationTests(TestCase):
    def setUp(self):
        self.url = reverse("reports:register")
        self.data = {
            "username": "ana_vecina",
            "first_name": "Ana",
            "last_name": "Pérez",
            "email": "ana@example.com",
            "password1": "a-strong-test-password",
            "password2": "a-strong-test-password",
        }

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_registration_requires_email_confirmation_before_login(self):
        response = self.client.post(self.url, self.data)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/email_confirmation.html")
        self.assertContains(response, "ana@example.com")
        self.assertEqual(len(mail.outbox), 1)
        user = get_user_model().objects.get(username="ana_vecina")
        self.assertFalse(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(
            PendingAccountVerification.objects.filter(user=user).exists()
        )

        login_response = self.client.post(
            reverse("reports:login"),
            {"username": "ana_vecina", "password": "a-strong-test-password"},
        )
        self.assertContains(login_response, "El usuario o la contraseña no son correctos.")

        token = re.search(r"/verificar-cuenta/([^/\s]+)", mail.outbox[0].body).group(1)
        verification_url = reverse("reports:verify_account_email", args=[token])
        self.client.get(verification_url)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

        confirmed_response = self.client.post(verification_url)
        user.refresh_from_db()
        self.assertEqual(confirmed_response.status_code, 200)
        self.assertTrue(user.is_active)
        self.assertFalse(
            PendingAccountVerification.objects.filter(user=user).exists()
        )
        self.assertContains(confirmed_response, "¡Cuenta activada!")

        login_response = self.client.post(
            reverse("reports:login"),
            {"username": "ana_vecina", "password": "a-strong-test-password"},
        )
        self.assertRedirects(login_response, reverse("reports:home"))

    def test_registration_rejects_an_existing_email_case_insensitively(self):
        get_user_model().objects.create_user(
            username="existing",
            password="test-password",
            email="ANA@example.com",
        )

        response = self.client.post(self.url, self.data)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ya existe una cuenta con este email.")
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_registration_link_is_available_from_login(self):
        response = self.client.get(reverse("reports:login"))

        self.assertContains(response, reverse("reports:register"))
        self.assertContains(response, "Registrate")

    @override_settings(
        GOOGLE_OAUTH_ENABLED=True,
        SOCIALACCOUNT_PROVIDERS={
            "google": {"APP": {"client_id": "test-client", "secret": "test-secret", "key": ""}}
        },
    )
    def test_google_registration_option_appears_when_oauth_is_configured(self):
        response = self.client.get(self.url)

        self.assertContains(response, "Registrarme con Google")
        self.assertContains(
            response,
            '<form class="google-register-form" method="post" action="/accounts/google/login/">',
        )

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_pending_account_can_request_another_confirmation_email(self):
        registration_response = self.client.post(self.url, self.data)
        user = get_user_model().objects.get(username="ana_vecina")
        self.assertEqual(registration_response.status_code, 200)

        response = self.client.post(
            reverse("reports:resend_account_verification"),
            {"email": self.data["email"]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Revisá tu email")
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, [self.data["email"]])
        self.assertFalse(user.is_active)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_resend_does_not_activate_disabled_accounts(self):
        user = get_user_model().objects.create_user(
            username="disabled",
            password="test-password",
            email="disabled@example.com",
            is_active=False,
        )

        response = self.client.post(
            reverse("reports:resend_account_verification"),
            {"email": user.email},
        )

        user.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(user.is_active)
        self.assertEqual(len(mail.outbox), 0)


class MyReportsTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="vecina",
            password="test-password",
            email="vecina@example.com",
        )
        self.other_user = user_model.objects.create_user(
            username="otra",
            password="test-password",
            email="otra@example.com",
        )
        self.url = reverse("reports:my_reports")

    def test_page_requires_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            f"{reverse('reports:login')}?next={self.url}",
        )

    def test_page_shows_only_reports_submitted_by_current_user(self):
        Report.objects.create(
            contact_name="Vecina",
            contact_email=self.user.email,
            submitted_by=self.user,
            category=Report.Category.POTHOLE,
            description="Bache frente a mi casa.",
            latitude="-35.836000",
            longitude="-61.870000",
            location_address="San Martín 123, Pehuajó",
            review_status=Report.ReviewStatus.PENDING,
        )
        Report.objects.create(
            contact_name="Otra",
            contact_email=self.other_user.email,
            submitted_by=self.other_user,
            category=Report.Category.LIGHTING,
            description="Este reporte pertenece a otra persona.",
            latitude="-35.837000",
            longitude="-61.871000",
            review_status=Report.ReviewStatus.APPROVED,
        )
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/my_reports.html")
        self.assertEqual(len(response.context["reports"]), 1)
        self.assertContains(response, "Bache frente a mi casa.")
        self.assertContains(response, "Pendiente de revisión")
        self.assertContains(response, "San Martín 123, Pehuajó")
        self.assertContains(response, "El equipo está revisando la información")
        self.assertContains(response, "Ver ubicación en el mapa")
        self.assertNotContains(response, "Este reporte pertenece a otra persona.")

    def test_page_offers_first_report_action_when_account_has_no_reports(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertContains(response, "Todavía no enviaste reportes")
        self.assertContains(response, reverse("reports:create"))

    def test_page_filters_only_the_current_users_reports(self):
        matching_report = Report.objects.create(
            contact_name="Vecina",
            contact_email=self.user.email,
            submitted_by=self.user,
            category=Report.Category.LIGHTING,
            description="El farol de la plaza está apagado.",
            latitude="-35.836000",
            longitude="-61.870000",
        )
        Report.objects.create(
            contact_name="Vecina",
            contact_email=self.user.email,
            submitted_by=self.user,
            category=Report.Category.POTHOLE,
            description="Hay un bache.",
            latitude="-35.836000",
            longitude="-61.870000",
        )
        Report.objects.create(
            contact_name="Otra",
            contact_email=self.other_user.email,
            submitted_by=self.other_user,
            category=Report.Category.LIGHTING,
            description="Reporte de otra cuenta.",
            latitude="-35.836000",
            longitude="-61.870000",
        )
        self.client.force_login(self.user)

        response = self.client.get(
            self.url,
            {"category": Report.Category.LIGHTING, "search": "farol"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["reports"]), [matching_report])
        self.assertContains(response, "El farol de la plaza está apagado.")
        self.assertNotContains(response, "Reporte de otra cuenta.")

    def test_invalid_filter_shows_error_instead_of_silently_ignoring_it(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url, {"status": "not-a-status"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["filter_form"].errors)
        self.assertContains(response, "No se aplicaron los filtros")

    def test_photo_is_only_available_to_the_report_owner(self):
        image_bytes = BytesIO()
        Image.new("RGB", (2, 2), color="red").save(image_bytes, format="PNG")
        upload = SimpleUploadedFile("reporte.png", image_bytes.getvalue(), "image/png")
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            report = Report.objects.create(
                contact_name="Vecina",
                contact_email=self.user.email,
                submitted_by=self.user,
                category=Report.Category.POTHOLE,
                description="Hay un bache.",
                latitude="-35.836000",
                longitude="-61.870000",
                photo=upload,
            )
            photo_url = reverse("reports:my_report_photo", args=[report.pk])

            self.client.force_login(self.user)
            page_response = self.client.get(self.url)
            self.assertContains(page_response, photo_url)
            self.assertContains(page_response, "Coordenadas:")
            response = self.client.get(photo_url)

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(b"".join(response.streaming_content), image_bytes.getvalue())

            self.client.force_login(self.other_user)
            self.assertEqual(self.client.get(photo_url).status_code, 404)

        self.client.logout()
        self.assertRedirects(
            self.client.get(photo_url),
            f"{reverse('reports:login')}?next={photo_url}",
        )


class PublicMapTests(TestCase):
    def setUp(self):
        self.url = reverse("reports:map")
        self.approved_report = Report.objects.create(
            contact_name="Contacto privado",
            contact_email="privado@example.com",
            category=Report.Category.POTHOLE,
            description="Descripción privada de prueba.",
            latitude="-35.836000",
            longitude="-61.870000",
            location_address="San Martín 123, Pehuajó",
            review_status=Report.ReviewStatus.APPROVED,
            email_verified=True,
        )
        Report.objects.create(
            contact_name="Otro contacto",
            category=Report.Category.LIGHTING,
            description="Este reporte sigue pendiente.",
            latitude="-35.837000",
            longitude="-61.871000",
        )
        Report.objects.create(
            contact_name="Email sin confirmar",
            contact_email="sin-confirmar@example.com",
            category=Report.Category.WASTE,
            description="No publicar antes de confirmar.",
            latitude="-35.838000",
            longitude="-61.872000",
            review_status=Report.ReviewStatus.APPROVED,
            email_verified=False,
        )

    def test_map_only_contains_approved_public_fields(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/base.html")
        self.assertEqual(
            response.context["reports"],
            [
                {
                    "latitude": Report.objects.get(pk=self.approved_report.pk).latitude,
                    "longitude": Report.objects.get(pk=self.approved_report.pk).longitude,
                    "location_address": "San Martín 123, Pehuajó",
                    "category": Report.Category.POTHOLE,
                    "status": Report.Status.RECEIVED,
                    "description": "Descripción privada de prueba.",
                }
            ],
        )
        self.assertContains(response, "pothole")
        self.assertContains(response, "location_address")
        self.assertContains(response, "tooltipopen")
        self.assertContains(response, "retryAfter")
        self.assertContains(response, "bindTooltip")
        self.assertContains(response, "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
        self.assertNotContains(response, "{s}.tile.openstreetmap.org")
        self.assertEqual(
            response.context["reports"][0]["description"],
            "Descripción privada de prueba.",
        )
        self.assertNotContains(response, "privado@example.com")
        self.assertNotContains(response, "Este reporte sigue pendiente.")


class ManagementMapTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.regular_user = user_model.objects.create_user(
            username="vecina",
            password="test-password",
        )
        self.staff_user = user_model.objects.create_user(
            username="equipo",
            password="test-password",
            is_staff=True,
        )
        self.url = reverse("reports:management_map")

    def test_map_requires_staff_access(self):
        anonymous_response = self.client.get(self.url)
        self.client.force_login(self.regular_user)
        regular_user_response = self.client.get(self.url)

        self.assertEqual(anonymous_response.status_code, 302)
        self.assertIn("/admin/login/", anonymous_response["Location"])
        self.assertEqual(regular_user_response.status_code, 302)
        self.assertIn("/admin/login/", regular_user_response["Location"])

    def test_staff_can_open_map_and_sees_header_link(self):
        self.client.force_login(self.staff_user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/management_map.html")
        self.assertContains(response, "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
        self.assertNotContains(response, "{s}.tile.openstreetmap.org")

        home_response = self.client.get(reverse("reports:home"))
        self.assertContains(home_response, self.url)
        self.assertContains(home_response, "Abrir mapa de gestión")

    def test_staff_map_includes_all_review_statuses_and_requested_details(self):
        review_statuses = (
            Report.ReviewStatus.PENDING,
            Report.ReviewStatus.PENDING_EMAIL,
            Report.ReviewStatus.APPROVED,
            Report.ReviewStatus.REJECTED,
        )
        for index, review_status in enumerate(review_statuses):
            Report.objects.create(
                contact_name=f"Contacto privado {index}",
                contact_email=(
                    "privado@example.com"
                    if review_status == Report.ReviewStatus.PENDING_EMAIL
                    else ""
                ),
                category=Report.Category.POTHOLE,
                description=f"Descripción privada {index}",
                latitude=f"-35.83{index:04d}",
                longitude=f"-61.87{index:04d}",
                location_address=f"Calle {index}, Pehuajó",
                review_status=review_status,
            )

        self.client.force_login(self.staff_user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reports/management_map.html")
        reports = response.context["reports"]
        self.assertEqual(len(reports), len(review_statuses))
        self.assertEqual(
            {report["review_status"] for report in reports},
            set(review_statuses),
        )
        for report in reports:
            self.assertEqual(
                set(report),
                {
                    "latitude",
                    "longitude",
                    "location_address",
                    "category",
                    "status",
                    "review_status",
                    "contact_name",
                    "description",
                    "email_verified",
                },
            )
        self.assertContains(response, "Pendiente de confirmar email")
        self.assertContains(response, "Contacto privado 0")
        self.assertContains(response, "email_verified")
        self.assertNotContains(response, "privado@example.com")
        self.assertIn(
            "Descripción privada 0",
            [report["description"] for report in reports],
        )


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AdminStatusNotificationTests(TestCase):
    def setUp(self):
        self.admin_user = get_user_model().objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.admin_user)
        self.report = Report.objects.create(
            contact_name="Ana",
            contact_email="ana@example.com",
            category=Report.Category.POTHOLE,
            description="Hay un bache.",
            latitude="-35.836000",
            longitude="-61.870000",
            email_verified=True,
        )
        self.change_url = reverse("admin:reports_report_change", args=[self.report.pk])
        self.form_data = {
            "contact_name": "Ana",
            "contact_email": "ana@example.com",
            "category": Report.Category.POTHOLE,
            "description": "Hay un bache.",
            "latitude": "-35.836000",
            "longitude": "-61.870000",
            "status": Report.Status.IN_PROGRESS,
            "review_status": Report.ReviewStatus.PENDING,
            "status_events-TOTAL_FORMS": "0",
            "status_events-INITIAL_FORMS": "0",
            "status_events-MIN_NUM_FORMS": "0",
            "status_events-MAX_NUM_FORMS": "1000",
        }

    def test_admin_uses_site_theme_preference(self):
        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'const appKey = "pehuajo-reporta-theme"')
        self.assertContains(response, 'const adminKey = "theme"')
        self.assertContains(response, "Inicio de Pehuajó Reporta")
        self.assertContains(response, reverse("reports:management_map"))

    def test_admin_can_validate_legacy_report_locations(self):
        self.report.location_validation_status = (
            Report.LocationValidationStatus.NOT_CHECKED
        )
        self.report.save(update_fields=("location_validation_status",))

        response = self.client.post(
            reverse("admin:reports_report_changelist"),
            {
                "action": "validate_report_locations",
                "_selected_action": [str(self.report.pk)],
                "index": "0",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.report.refresh_from_db()
        self.assertEqual(
            self.report.location_validation_status,
            Report.LocationValidationStatus.INSIDE,
        )

    def test_status_change_emails_confirmed_contact(self):
        response = self.client.post(self.change_url, self.form_data)

        self.assertEqual(response.status_code, 302)
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, Report.Status.IN_PROGRESS)
        status_event = self.report.status_events.get(
            previous_status=Report.Status.RECEIVED
        )
        self.assertEqual(status_event.status, Report.Status.IN_PROGRESS)
        self.assertFalse(status_event.is_baseline)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["ana@example.com"])
        self.assertIn("Recibido", mail.outbox[0].body)
        self.assertIn("En curso", mail.outbox[0].body)

    def test_review_status_change_emails_the_account_owner(self):
        self.report.submitted_by = self.admin_user
        self.report.save(update_fields=("submitted_by",))
        response = self.client.post(
            self.change_url,
            {
                **self.form_data,
                "submitted_by": str(self.admin_user.pk),
                "review_status": Report.ReviewStatus.APPROVED,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.report.refresh_from_db()
        self.assertEqual(self.report.review_status, Report.ReviewStatus.APPROVED)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Pendiente de revisión", mail.outbox[0].body)
        self.assertIn("Aprobado para publicar", mail.outbox[0].body)
        self.assertIn(reverse("reports:my_reports"), mail.outbox[0].body)

    def test_bulk_approval_emails_the_account_owner(self):
        self.report.submitted_by = self.admin_user
        self.report.save(update_fields=("submitted_by",))
        response = self.client.post(
            reverse("admin:reports_report_changelist"),
            {
                "action": "approve_reports",
                "_selected_action": [str(self.report.pk)],
                "index": "0",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.report.refresh_from_db()
        self.assertEqual(self.report.review_status, Report.ReviewStatus.APPROVED)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Aprobado para publicar", mail.outbox[0].body)

    def test_editing_without_status_change_does_not_send_email(self):
        self.client.post(
            self.change_url,
            {**self.form_data, "status": Report.Status.RECEIVED},
        )

        self.assertEqual(len(mail.outbox), 0)

    def test_status_change_does_not_email_unconfirmed_contact(self):
        self.report.email_verified = False
        self.report.save(update_fields=("email_verified",))

        self.client.post(self.change_url, self.form_data)

        self.assertEqual(len(mail.outbox), 0)


class AddressSearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("reports:search_address")

    def tearDown(self):
        cache.clear()

    def test_search_rejects_short_query(self):
        response = self.client.get(self.url, {"q": "ab"})

        self.assertEqual(response.status_code, 400)

    def test_reverse_search_rejects_invalid_coordinates(self):
        response = self.client.get(
            reverse("reports:reverse_address"),
            {"lat": "91", "lon": "-61.9"},
        )

        self.assertEqual(response.status_code, 400)

    @patch("reports.views.urlopen")
    def test_reverse_search_returns_address_for_map_point(self, mock_urlopen):
        mock_urlopen.return_value = BytesIO(
            json.dumps(
                {
                    "display_name": "Alem y Alfonsín, Pehuajó, Buenos Aires",
                    "lat": "-35.812281",
                    "lon": "-61.897967",
                }
            ).encode()
        )

        response = self.client.get(
            reverse("reports:reverse_address"),
            {"lat": "-35.812281", "lon": "-61.897967"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"address": "Alem y Alfonsín, Pehuajó, Buenos Aires"},
        )
        request = mock_urlopen.call_args.args[0]
        self.assertIn("reverse?", request.full_url)
        self.assertIn("lat=-35.812281", request.full_url)

    @patch("reports.views.urlopen")
    def test_reverse_search_includes_street_number_and_locality(self, mock_urlopen):
        cache.set(
            "reverse-address:-35.812281:-61.897967",
            {"address": "San Martín"},
            timeout=60,
        )
        mock_urlopen.return_value = BytesIO(
            json.dumps(
                {
                    "display_name": "San Martín",
                    "address": {
                        "road": "San Martín",
                        "house_number": "123",
                        "city": "Pehuajó",
                        "county": "Partido de Pehuajó",
                        "state": "Buenos Aires",
                        "country": "Argentina",
                    },
                }
            ).encode()
        )

        response = self.client.get(
            reverse("reports:reverse_address"),
            {"lat": "-35.812281", "lon": "-61.897967"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "address": (
                    "San Martín 123, Pehuajó, Partido de Pehuajó, "
                    "Buenos Aires, Argentina"
                )
            },
        )

    @patch("reports.views.urlopen")
    def test_reverse_search_reports_when_point_has_no_address(self, mock_urlopen):
        mock_urlopen.return_value = BytesIO(json.dumps({}).encode())

        response = self.client.get(
            reverse("reports:reverse_address"),
            {"lat": "-35.812281", "lon": "-61.897967"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertIn("error", response.json())

    def test_intersection_query_accepts_common_separators(self):
        self.assertEqual(_intersection_streets("Alem y Alfonsín"), ("Alem", "Alfonsín"))
        self.assertEqual(
            _intersection_streets("Alem esq. Alfonsín"),
            ("Alem", "Alfonsín"),
        )
        self.assertEqual(
            _intersection_streets("Alem & Alfonsín"),
            ("Alem", "Alfonsín"),
        )

    def test_segment_intersection_finds_crossing_point(self):
        crossing = _segment_intersection(
            (-35.81, -61.91),
            (-35.81, -61.89),
            (-35.82, -61.90),
            (-35.80, -61.90),
        )

        self.assertIsNotNone(crossing)
        self.assertAlmostEqual(crossing[0], -35.81, places=6)
        self.assertAlmostEqual(crossing[1], -61.90, places=6)

    @patch("reports.views.time.sleep")
    @patch("reports.views.urlopen")
    def test_search_returns_intersection_point(self, mock_urlopen, mock_sleep):
        street_geometry = [
            {
                "category": "highway",
                "name": "Leandro N. Alem",
                "geojson": {
                    "type": "LineString",
                    "coordinates": [[-61.91, -35.81], [-61.89, -35.81]],
                },
            },
            {
                "category": "highway",
                "name": "Presidente Raúl Ricardo Alfonsín",
                "geojson": {
                    "type": "LineString",
                    "coordinates": [[-61.90, -35.82], [-61.90, -35.80]],
                },
            },
        ]
        mock_urlopen.side_effect = [
            BytesIO(json.dumps([street_geometry[0]]).encode()),
            BytesIO(json.dumps([street_geometry[1]]).encode()),
        ]

        response = self.client.get(self.url, {"q": "Alem y Alfonsín"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["results"],
            [
                {
                    "label": "Esquina de Alem y Alfonsín, Pehuajó",
                    "latitude": "-35.810000",
                    "longitude": "-61.900000",
                }
            ],
        )
        self.assertEqual(mock_urlopen.call_count, 2)
        self.assertIn("Alem", mock_urlopen.call_args_list[0].args[0].full_url)
        self.assertIn("Alfons", mock_urlopen.call_args_list[1].args[0].full_url)

    @patch("reports.views.urlopen")
    def test_search_returns_address_and_coordinates(self, mock_urlopen):
        mock_urlopen.return_value = BytesIO(
            json.dumps(
                [
                    {
                        "display_name": "San Martín 300, Pehuajó",
                        "lat": "-35.836",
                        "lon": "-61.870",
                    }
                ]
            ).encode()
        )

        response = self.client.get(self.url, {"q": "San Martín 300"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["results"],
            [
                {
                    "label": "San Martín 300, Pehuajó",
                    "latitude": "-35.836",
                    "longitude": "-61.870",
                }
            ],
        )
        request = mock_urlopen.call_args.args[0]
        self.assertIn("Pehuaj%C3%B3", request.full_url)
        self.assertEqual(request.get_header("User-agent"), "PehuajoReporta/0.1 (address search)")
