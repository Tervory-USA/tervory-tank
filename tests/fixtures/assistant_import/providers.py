"""Synthetic records in the documented privacy-export layouts, containing no account data."""

import json
from zipfile import ZipFile


def build(path, source):
    if source == "copilot":
        path.write_text(
            'Conversation,Time,Author,Message\nArchive,2026-02-17T14:36:11,user,"Hello, world"\nArchive,2026-02-17T14:36:12,AI,Reply\n'
        )
        return
    with ZipFile(path, "w") as archive:
        if source == "grok":
            conv = {"id": "c", "title": "Archive", "leaf_response_id": "two"}
            first = {
                "_id": "one",
                "message": "Hello",
                "sender": "human",
                "file_attachments": ["asset"],
                "create_time": {"$date": {"$numberLong": "1770000000000"}},
            }
            second = {
                "_id": "two",
                "parent_response_id": "one",
                "message": "Reply",
                "sender": "ASSISTANT",
                "model": "historic",
            }
            archive.writestr(
                "export_data/account/prod-grok-backend.json",
                json.dumps(
                    {
                        "conversations": [
                            {
                                "conversation": conv,
                                "responses": [
                                    {"response": first},
                                    {"response": second},
                                ],
                            }
                        ]
                    }
                ),
            )
            archive.writestr(
                "export_data/account/prod-mc-asset-server/asset/content", b"file"
            )
        elif source == "claude":
            archive.writestr(
                "conversations.json",
                json.dumps(
                    [
                        {
                            "uuid": "conversation",
                            "name": "Archive",
                            "created_at": "2026-02-17T14:36:11Z",
                            "chat_messages": [
                                {
                                    "uuid": "first",
                                    "text": "Hello",
                                    "sender": "human",
                                    "created_at": "2026-02-17T14:36:11Z",
                                },
                                {
                                    "uuid": "second",
                                    "text": "Reply",
                                    "sender": "assistant",
                                    "created_at": "2026-02-17T14:36:12Z",
                                },
                            ],
                        }
                    ]
                ),
            )
            archive.writestr(
                "projects.json",
                json.dumps(
                    [
                        {
                            "uuid": "project",
                            "name": "Archive",
                            "prompt_template": "Review this",
                        }
                    ]
                ),
            )
            archive.writestr(
                "memories.json",
                json.dumps(
                    [{"conversations_memory": "Review me", "project_memories": {}}]
                ),
            )
        elif source == "gemini-prompted":
            prefix = "Takeout/My Activity/Gemini Apps/"
            archive.writestr(prefix + "photo.png", b"image")
            archive.writestr(
                prefix + "MyActivity.json",
                json.dumps(
                    [
                        {
                            "title": "Prompted a question",
                            "time": "2026-02-17T14:36:11Z",
                            "details": [{"url": "https://gemini.google.com/app/c/abc"}],
                            "imageFile": "photo.png",
                            "safeHtmlItem": [
                                {"html": "<p>A reply &amp; a citation</p>"}
                            ],
                        }
                    ]
                ),
            )
        else:
            archive.writestr(
                "Takeout/My Activity/Gemini Apps/MyActivity.json",
                json.dumps(
                    [
                        {
                            "header": "Gemini",
                            "title": "Used Gemini Apps",
                            "titleUrl": "https://gemini.google.com/app/c/abc",
                            "time": "2026-02-17T14:36:11Z",
                            "products": ["Gemini Apps"],
                            "details": [
                                {"name": "Request", "value": "Hello"},
                                {"name": "Response", "value": "Reply"},
                            ],
                        }
                    ]
                ),
            )
