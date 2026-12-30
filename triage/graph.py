import json
import os
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import quote

import msal
import requests

BASE = "https://graph.microsoft.com/v1.0"
SCOPES = [
    "User.Read",
    "Chat.Read",
    "ChatMessage.Send",
    "ChannelMessage.Read.All",
    "ChannelMessage.Send",
]


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def content(message):
    body = message.get("body") or {}
    raw = body.get("content", "")
    if body.get("contentType") == "html":
        parser = Text()
        parser.feed(raw)
        raw = " ".join(parser.parts)
    parts = [message.get("subject"), raw]
    for attachment in message.get("attachments") or []:
        card = attachment.get("content")
        if card:
            try:

                def collect(obj):
                    if isinstance(obj, dict):
                        for key, value in obj.items():
                            if key in ("text", "title", "value", "name") and isinstance(
                                value, str
                            ):
                                parts.append(value)
                            elif isinstance(value, (list, dict)):
                                collect(value)
                    elif isinstance(obj, list):
                        for item in obj:
                            collect(item)

                collect(json.loads(card))
            except ValueError:
                parts.append(card)
    return " ".join(" ".join(filter(None, parts)).split())[:4000]


def segment(value):
    return quote(value, safe="")


class Graph:
    def __init__(self, cfg):
        self.cfg = cfg
        self.client = msal.PublicClientApplication(
            os.environ["MS_CLIENT_ID"],
            authority="https://login.microsoftonline.com/" + cfg["tenant"],
        )
        flow = self.client.initiate_device_flow(scopes=SCOPES)
        if "message" not in flow:
            raise RuntimeError(flow.get("error", "Device login unavailable"))
        print(flow["message"], flush=True)
        result = self.client.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise RuntimeError(result.get("error", "Login failed"))
        self.account = self.client.get_accounts()[0]
        self.me = self.request("/me")["id"]

    def request(self, path, payload=None):
        token = self.client.acquire_token_silent(SCOPES, account=self.account)
        if not token or "access_token" not in token:
            raise RuntimeError("Login expired")
        response = requests.request(
            "POST" if payload else "GET",
            BASE + path,
            json=payload,
            headers={"Authorization": "Bearer " + token["access_token"]},
            timeout=25,
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.status_code != (201 if payload else 200):
            raise RuntimeError("Unexpected Graph response")
        return response.json()

    def send(self, item, answer):
        # Recheck the source immediately before writing, including replies to old roots.
        current = self.request(item["source"])
        if (
            current.get("deletedDateTime")
            or current["lastModifiedDateTime"] != item["version"]
            or content(current) != item["body"]
        ):
            raise ValueError("Source changed")
        if (
            item["kind"] == "alert"
            and self.request(item["target"] + "?$top=1")["value"]
        ):
            raise ValueError("Thread already has replies")
        self.request(
            item["target"], {"body": {"contentType": "text", "content": answer}}
        )

    def sources(self):
        for channel in self.cfg.get("channels", []):
            path = f"/teams/{segment(channel['team'])}/channels/{segment(channel['id'])}/messages"
            yield path, channel, False
        for chat in self.request(
            "/me/chats?$top=50&$orderby=lastMessagePreview/createdDateTime%20desc"
        )["value"][: self.cfg.get("chat_limit", 30)]:
            direct = chat["chatType"] == "oneOnOne"
            yield (
                "/chats/" + segment(chat["id"]) + "/messages",
                {
                    "name": chat.get("topic")
                    or ("Direct chat" if direct else "Group chat")
                },
                direct,
            )

    def scan(self, path, channel, direct, since):
        chat = path.startswith("/chats/")
        page = path + "?$top=50" + ("" if chat else "&$expand=replies")
        for root in self.pages(page, since if chat else None, limit=3 if chat else 5):
            thread = path + "/" + segment(root["id"])
            replies = root.get("replies") or []
            if root.get("replies@odata.nextLink"):
                replies.extend(
                    self.pages(self.relative(root["replies@odata.nextLink"]), None)
                )
            for msg in [root, *replies]:
                if (
                    msg.get("messageType") != "message"
                    or msg.get("deletedDateTime")
                    or datetime.fromisoformat(msg["createdDateTime"]) < since
                ):
                    continue
                sender = msg.get("from") or {}
                identity = sender.get("user") or sender.get("application") or {}
                if identity.get("id") == self.me:
                    continue
                mention = any(
                    ((m.get("mentioned") or {}).get("user") or {}).get("id") == self.me
                    for m in msg.get("mentions", [])
                )
                alert = bool(channel.get("alerts") and msg is root)
                if not (alert or direct or mention):
                    continue
                body = content(msg)
                if not body:
                    continue
                source = (
                    thread if msg is root else thread + "/replies/" + segment(msg["id"])
                )
                url = msg.get(
                    "webUrl"
                ) or "https://teams.microsoft.com/l/message/" + path.split("/")[
                    -2
                ] + "/" + segment(msg["id"])
                yield dict(
                    source=source,
                    version=msg["lastModifiedDateTime"],
                    target=path if chat else thread + "/replies",
                    kind="alert" if alert else "question",
                    author=identity.get("displayName") or "Unknown",
                    sender=identity.get("id"),
                    channel=channel["name"],
                    body=body,
                    created=msg["createdDateTime"],
                    url=url
                    if re.match(
                        r"https://teams\.(microsoft\.com|cloud\.microsoft)/", url
                    )
                    else "",
                    context=content(root) if msg is not root else "",
                )

    @staticmethod
    def relative(link):
        if not link.startswith(BASE + "/"):
            raise ValueError("Unexpected pagination host")
        return link[len(BASE) :]

    def pages(self, path, since, limit=5):
        for _ in range(limit):
            page = self.request(path)
            yield from page["value"]
            if not page.get("@odata.nextLink"):
                return
            if since and all(
                datetime.fromisoformat(m["lastModifiedDateTime"]) < since
                for m in page["value"]
            ):
                return
            path = self.relative(page["@odata.nextLink"])
