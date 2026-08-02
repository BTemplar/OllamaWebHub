from django.test import Client, TestCase
from django.urls import reverse


class HealthViewTests(TestCase):
    def test_health_ok(self):
        client = Client()
        response = client.get(reverse("health"))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["database"], "ok")
        self.assertEqual(payload["cache"], "ok")
