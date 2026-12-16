from typing import Protocol


class ChannelAdapter(Protocol):
    """Interface for channel adapters that send outbound text messages.

    Contract:
        Outbound messaging channels must implement the `send_text` method.
    """

    def send_text(self, to_e164: str, body: str) -> str:
        """Send a text message to the given phone number.

        Args:
            to_e164: The recipient's phone number in E.164 format.
            body: The text message body.

        Returns:
            The provider's outbound message ID.
        """
        ...