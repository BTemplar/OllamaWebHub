import io
import base64
import unittest
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from ollama.image_processor import get_validated_image_bytes, image_to_base64, validate_image
from ollama.models import ChatBranch
from ollama.templatetags.markdown_filter import markdown_filter
from ollama.tools import execute_tool


def create_valid_image_bytes():
    img = Image.new("RGB", (100, 100), color="red")
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format="PNG")
    return img_byte_arr.getvalue()


class TestValidateImage(unittest.TestCase):
    def test_valid_image(self):
        valid_image = io.BytesIO(create_valid_image_bytes())
        self.assertTrue(validate_image(valid_image))

    def test_invalid_image(self):
        invalid_image = io.BytesIO(b"invalid image data")
        self.assertFalse(validate_image(invalid_image))

    def test_oversized_image_rejected(self):
        oversized = io.BytesIO(create_valid_image_bytes())
        oversized.size = 20 * 1024 * 1024
        self.assertFalse(validate_image(oversized, max_size_bytes=1024))

    def test_file_pointer_reset_after_validation(self):
        content = create_valid_image_bytes()
        file = io.BytesIO(content)
        file.seek(0)
        validate_image(file)
        self.assertEqual(file.tell(), 0)


class TestImageToBase64(unittest.TestCase):
    def test_successful_conversion(self):
        valid_image = io.BytesIO(create_valid_image_bytes())
        base64_str = image_to_base64(valid_image)
        decoded_data = base64.b64decode(base64_str)
        self.assertEqual(decoded_data, create_valid_image_bytes())

    def test_invalid_image_raises_error(self):
        invalid_image = io.BytesIO(b"invalid data")
        with self.assertRaises(ValueError) as context:
            image_to_base64(invalid_image)
        self.assertEqual(
            str(context.exception), "The provided file is not a valid image."
        )

    def test_validate_image_called(self):
        with patch("ollama.image_processor.get_validated_image_bytes") as mock_get:
            mock_get.return_value = b"data"
            file = io.BytesIO(b"data")
            image_to_base64(file)
            mock_get.assert_called_once_with(file, None)

    def test_read_error_wrapped(self):
        with patch(
            "ollama.image_processor.get_validated_image_bytes",
            side_effect=OSError("Read error"),
        ):
            with self.assertRaises(ValueError) as context:
                image_to_base64(io.BytesIO(b"data"))
            self.assertEqual(str(context.exception), "Error processing image: Read error")


class TestGetValidatedImageBytes(unittest.TestCase):
    def test_mock_file_read(self):
        mock_file = MagicMock()
        mock_file.size = 100
        mock_file.read.return_value = create_valid_image_bytes()
        data = get_validated_image_bytes(mock_file)
        self.assertEqual(data, create_valid_image_bytes())


class MarkdownSanitizerTests(TestCase):
    def test_script_tags_stripped(self):
        html = markdown_filter('Hello <script>alert("xss")</script> world')
        self.assertNotIn("<script", str(html).lower())
        self.assertNotIn("alert(", str(html))

    def test_javascript_url_stripped(self):
        html = markdown_filter('[click](javascript:alert(1))')
        self.assertNotIn("javascript:", str(html).lower())

    def test_safe_markdown_preserved(self):
        html = str(markdown_filter("**bold** and `code`"))
        self.assertIn("<strong>", html)
        self.assertIn("<code>", html)

    def test_error_fallback_escapes_html(self):
        with patch(
            "ollama.templatetags.markdown_filter.process_code_blocks",
            side_effect=RuntimeError("boom"),
        ):
            html = str(markdown_filter("<img src=x onerror=alert(1)>"))
        self.assertIn("&lt;img", html)
        self.assertNotIn("<img src=x", html)


class CalculatorToolTests(TestCase):
    def test_basic_expression(self):
        result = execute_tool("calculator", {"expression": "(3 + 5) * 2"})
        self.assertEqual(result, "16")

    def test_rejects_huge_exponent(self):
        result = execute_tool("calculator", {"expression": "2 ** 1000"})
        self.assertTrue(result.startswith("Error:"))
        self.assertIn("exponent", result.lower())

    def test_rejects_unsupported_nodes(self):
        result = execute_tool("calculator", {"expression": "__import__('os')"})
        self.assertTrue(result.startswith("Error:"))


@override_settings(TEOR_ENABLED=True)
class TeorProfileRedirectTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass12345")
        self.client = Client()
        self.client.login(username="alice", password="pass12345")

    @patch("ollama.views.save_teor_profile")
    @patch("ollama.views.parse_profile_post")
    def test_external_next_rejected(self, mock_parse, mock_save):
        mock_parse.return_value = ("Alice", 30, 1, "desc")
        response = self.client.post(
            reverse("teor_profile_save"),
            {
                "display_name": "Alice",
                "age": "30",
                "gender": "1",
                "description": "desc",
                "next": "https://evil.example/phish",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/teor/")

    @patch("ollama.views.save_teor_profile")
    @patch("ollama.views.parse_profile_post")
    def test_relative_next_allowed(self, mock_parse, mock_save):
        mock_parse.return_value = ("Alice", 30, 1, "desc")
        response = self.client.post(
            reverse("teor_profile_save"),
            {
                "display_name": "Alice",
                "age": "30",
                "gender": "1",
                "description": "desc",
                "next": "/teor/persona/1/",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/teor/persona/1/")


class ChatOwnershipTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pass12345")
        self.other = User.objects.create_user(username="other", password="pass12345")
        self.branch = ChatBranch.objects.create(
            name="Owner chat",
            user=self.owner,
            selected_model="llama3:latest",
        )
        self.client = Client()

    def test_foreign_branch_detail_is_404(self):
        self.client.login(username="other", password="pass12345")
        response = self.client.get(reverse("chat_detail", args=[self.branch.id]))
        self.assertEqual(response.status_code, 404)

    def test_foreign_branch_delete_is_404(self):
        self.client.login(username="other", password="pass12345")
        response = self.client.post(reverse("chat_delete", args=[self.branch.id]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(ChatBranch.objects.filter(id=self.branch.id).exists())


if __name__ == "__main__":
    unittest.main()
