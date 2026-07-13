from typing import Any, Optional

import requests
from django.conf import settings

_client: Optional["TeorAPI"] = None

GENDER_FEMALE = 0
GENDER_MALE = 1
GENDER_CHOICES = (
    (GENDER_FEMALE, "девушка"),
    (GENDER_MALE, "мужчина"),
)


def get_teor_client() -> "TeorAPI":
    """
    Return a process-wide singleton TEOR API client.

    Returns:
        TeorAPI: Shared client instance configured from Django settings.
    """
    global _client
    if _client is None:
        _client = TeorAPI(
            api_url=settings.TEOR_API_URL,
            timeout=settings.TEOR_REQUEST_TIMEOUT,
        )
    return _client


class TeorAPI:
    """HTTP client for the TEOR FastAPI service."""

    def __init__(self, api_url: str, timeout: int = 300) -> None:
        """
        Initialize the API client.

        Args:
            api_url (str): TEOR base URL, e.g. ``http://localhost:8000``.
            timeout (int): Request timeout in seconds.
        """
        self.api_url = api_url.rstrip("/")
        self.timeout = timeout

    def _url(self, endpoint: str) -> str:
        """Build an absolute URL for an endpoint path."""
        return f"{self.api_url}/{endpoint.lstrip('/')}"

    def _post(self, endpoint: str, data: dict[str, Any]) -> dict[str, Any]:
        """
        Send a JSON POST request to TEOR.

        Args:
            endpoint (str): Endpoint path, with or without a leading slash.
            data (dict[str, Any]): JSON request body.

        Returns:
            dict[str, Any]: Parsed JSON response.

        Raises:
            requests.exceptions.RequestException: If the HTTP request fails.
        """
        response = requests.post(
            self._url(endpoint),
            json=data,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def _get(
        self,
        endpoint: str,
        params: Optional[dict[str, Any]] = None,
    ) -> Any:
        """
        Send a GET request to TEOR.

        Args:
            endpoint (str): Endpoint path.
            params (Optional[dict[str, Any]]): Query parameters.

        Returns:
            Any: Parsed JSON response.

        Raises:
            requests.exceptions.RequestException: If the HTTP request fails.
        """
        response = requests.get(
            self._url(endpoint),
            params=params,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def _patch(self, endpoint: str, data: dict[str, Any]) -> dict[str, Any]:
        """
        Send a JSON PATCH request to TEOR.

        Args:
            endpoint (str): Endpoint path.
            data (dict[str, Any]): JSON request body.

        Returns:
            dict[str, Any]: Parsed JSON response.

        Raises:
            requests.exceptions.RequestException: If the HTTP request fails.
        """
        response = requests.patch(
            self._url(endpoint),
            json=data,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def _delete(self, endpoint: str) -> dict[str, Any]:
        """
        Send a DELETE request to TEOR.

        Args:
            endpoint (str): Endpoint path.

        Returns:
            dict[str, Any]: Parsed JSON response.

        Raises:
            requests.exceptions.RequestException: If the HTTP request fails.
        """
        response = requests.delete(self._url(endpoint), timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def create_persona(
        self,
        name: str,
        age: int,
        gender: int,
        description: str,
    ) -> dict[str, Any]:
        """
        Create a TEOR Persona from a text profile.

        Args:
            name (str): Persona display name.
            age (int): Persona age.
            gender (int): ``0`` (female) or ``1`` (male).
            description (str): Persona profile description.

        Returns:
            dict[str, Any]: TEOR ``/create_persona`` response.
        """
        return self._post(
            "create_persona",
            {
                "name": name,
                "age": age,
                "gender": gender,
                "description": description,
            },
        )

    def register_interlocutor(
        self,
        persona_id: str,
        name: str,
        gender: int,
        age: Optional[int] = None,
        description: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Register or retrieve a TEOR interlocutor for the Persona.

        Args:
            persona_id (str): TEOR Persona id.
            name (str): Interlocutor display name.
            gender (int): ``0`` (female) or ``1`` (male).
            age (Optional[int]): Optional age.
            description (Optional[str]): Optional relationship description.

        Returns:
            dict[str, Any]: TEOR ``/register_interlocutor`` response.
        """
        return self._post(
            "register_interlocutor",
            {
                "persona_id": persona_id,
                "name": name,
                "age": age,
                "gender": gender,
                "description": description or None,
            },
        )

    def list_interlocutors(self, persona_id: str) -> list[dict[str, Any]]:
        """
        List known interlocutors for a Persona.

        Args:
            persona_id (str): TEOR Persona id.

        Returns:
            list[dict[str, Any]]: Interlocutor summaries.
        """
        return self._get(f"persona/{persona_id}/interlocutors")

    def get_interlocutor(
        self, persona_id: str, interlocutor_id: str
    ) -> dict[str, Any]:
        """
        Fetch full interlocutor state for a Persona pair.

        Args:
            persona_id (str): TEOR Persona id.
            interlocutor_id (str): TEOR Interlocutor id.

        Returns:
            dict[str, Any]: Full interlocutor state.
        """
        return self._get(
            f"persona/{persona_id}/interlocutors/{interlocutor_id}"
        )

    def patch_interlocutor(
        self,
        persona_id: str,
        interlocutor_id: str,
        **fields: Any,
    ) -> dict[str, Any]:
        """
        Partially update interlocutor profile/state.

        Args:
            persona_id (str): TEOR Persona id.
            interlocutor_id (str): TEOR Interlocutor id.
            **fields: Fields accepted by TEOR PATCH.

        Returns:
            dict[str, Any]: Updated interlocutor state.
        """
        return self._patch(
            f"persona/{persona_id}/interlocutors/{interlocutor_id}",
            fields,
        )

    def get_chat_history(
        self,
        persona_id: str,
        interlocutor_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """
        Fetch chat history for a Persona + Interlocutor pair.

        Args:
            persona_id (str): TEOR Persona id.
            interlocutor_id (str): TEOR Interlocutor id.
            limit (int): Page size (1-500).
            offset (int): Offset from the start of history.

        Returns:
            dict[str, Any]: History payload with ``messages``.
        """
        return self._get(
            "chat",
            params={
                "persona_id": persona_id,
                "interlocutor_id": interlocutor_id,
                "limit": limit,
                "offset": offset,
            },
        )

    def chat(
        self, persona_id: str, interlocutor_id: str, message: str
    ) -> dict[str, Any]:
        """
        Execute one TEOR dialogue step.

        Args:
            persona_id (str): TEOR Persona id.
            interlocutor_id (str): TEOR Interlocutor id.
            message (str): User message.

        Returns:
            dict[str, Any]: TEOR ``/chat`` response.
        """
        return self._post(
            "chat",
            {
                "persona_id": persona_id,
                "interlocutor_id": interlocutor_id,
                "message": message,
            },
        )

    def delete_chat(
        self, persona_id: str, interlocutor_id: str
    ) -> dict[str, Any]:
        """
        Delete chat history and related SQL traces for a pair.

        Args:
            persona_id (str): TEOR Persona id.
            interlocutor_id (str): TEOR Interlocutor id.

        Returns:
            dict[str, Any]: Deletion summary.
        """
        return self._delete(
            f"persona/{persona_id}/interlocutors/{interlocutor_id}/chat"
        )

    def delete_interlocutor(
        self, persona_id: str, interlocutor_id: str
    ) -> dict[str, Any]:
        """
        Soft-delete an interlocutor via ``deletion_requested_at``.

        Args:
            persona_id (str): TEOR Persona id.
            interlocutor_id (str): TEOR Interlocutor id.

        Returns:
            dict[str, Any]: Soft-delete confirmation.
        """
        return self._delete(
            f"persona/{persona_id}/interlocutors/{interlocutor_id}"
        )

    def delete_persona(self, persona_id: str) -> dict[str, Any]:
        """
        Soft-delete a Persona via ``deletion_requested_at``.

        Args:
            persona_id (str): TEOR Persona id.

        Returns:
            dict[str, Any]: Soft-delete confirmation.
        """
        return self._delete(f"persona/{persona_id}")

    def is_available(self, timeout: int = 5) -> bool:
        """
        Check whether the TEOR HTTP API responds.

        Args:
            timeout (int): Probe timeout in seconds.

        Returns:
            bool: True when the service is reachable.
        """
        try:
            response = requests.get(f"{self.api_url}/docs", timeout=timeout)
            return response.status_code < 500
        except requests.exceptions.RequestException:
            return False
