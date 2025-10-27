"""
CosmosDB Session Manager for WebSocket Realtime API.

Manages conversation history and transcriptions in CosmosDB.
"""

from azure.cosmos import CosmosClient, PartitionKey
import os
from datetime import datetime
from typing import List, Dict, Optional


class CosmosSessionManager:
    """
    Manages session data in CosmosDB for the WebSocket realtime API.

    Stores conversation transcriptions, user inputs, and assistant responses.
    """

    def __init__(self, session_id: str, db_name: str = "ChatDB", container_name: str = "Sessions"):
        """
        Initialize CosmosDB session manager.

        Args:
            session_id: Unique identifier for the session
            db_name: Name of the CosmosDB database (default: ChatDB)
            container_name: Name of the container (default: RealtimeSessions)
        """
        self.session_id = session_id
        self.cosmos_uri = os.environ.get("COSMOS_URI")
        self.cosmos_key = os.environ.get("COSMOS_KEY")

        if not self.cosmos_uri or not self.cosmos_key:
            raise ValueError("COSMOS_URI and COSMOS_KEY environment variables must be set")

        self.client = CosmosClient(self.cosmos_uri, credential=self.cosmos_key)
        self.db = self.client.create_database_if_not_exists(id=db_name)
        self.container = self.db.create_container_if_not_exists(
            id=container_name,
            partition_key=PartitionKey(path="/session_id")
        )

        self.messages = self._load_messages()

    def _load_messages(self) -> List[Dict[str, str]]:
        """
        Load existing messages from CosmosDB.

        Returns:
            List of message dictionaries with role and content
        """
        try:
            item = self.container.read_item(item=self.session_id, partition_key=self.session_id)
            return item.get("messages", [])
        except Exception:
            # Session doesn't exist yet, return empty list
            return []

    def save(self):
        """
        Save the current session state to CosmosDB.
        """
        self.container.upsert_item({
            "id": self.session_id,
            "session_id": self.session_id,
            "created_at": datetime.utcnow().isoformat(),
            "messages": self.messages
        })

    def add_message(self, role: str, content: str, metadata: Optional[Dict] = None):
        """
        Add a message to the session and save to CosmosDB.

        Args:
            role: Message role (user, assistant, system)
            content: Message content (transcript or response text)
            metadata: Optional metadata (e.g., timestamp, audio info)
        """
        message = {
            "role": role,
            "content": content,
            "timestamp": datetime.utcnow().isoformat()
        }

        if metadata:
            message["metadata"] = metadata

        self.messages.append(message)
        self.save()

    def add_user_transcript(self, transcript: str):
        """
        Add a user transcript to the session.

        Args:
            transcript: User's voice input transcription
        """
        self.add_message("user", transcript)

    def add_assistant_response(self, response: str):
        """
        Add an assistant response to the session.

        Args:
            response: Assistant's response text
        """
        self.add_message("assistant", response)

    def clear(self):
        """
        Clear all messages in the session and save to CosmosDB.
        """
        self.messages = []
        self.save()

    def list_all_sessions(self) -> List[Dict]:
        """
        List all realtime sessions from CosmosDB.

        Returns:
            List of session summaries with id, created_at, message_count, and title
        """
        try:
            query = "SELECT * FROM c ORDER BY c.created_at DESC"
            items = list(self.container.query_items(query=query, enable_cross_partition_query=True))

            sessions = []
            for item in items:
                session_data = {
                    "id": item["session_id"],
                    "created_at": item.get("created_at", ""),
                    "message_count": len(item.get("messages", [])),
                    "title": self._generate_title(item.get("messages", []))
                }
                sessions.append(session_data)

            return sessions
        except Exception as e:
            print(f"Error listing sessions: {e}")
            return []

    def _generate_title(self, messages: List[Dict]) -> str:
        """
        Generate a title for the session based on the first user message.

        Args:
            messages: List of messages in the session

        Returns:
            Session title (first 50 chars of first user message or default)
        """
        for msg in messages:
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if content:
                    return content[:50] + ("..." if len(content) > 50 else "")

        return "Untitled Session"

    def get_history(self) -> List[Dict]:
        """
        Get the full conversation history for this session.

        Returns:
            List of all messages in the session
        """
        return self.messages
