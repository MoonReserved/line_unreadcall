# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Read only the LINE entries in the macOS iPhone notification mirror."""
import datetime as dt
import hashlib
import json
import plistlib
import uuid
from pathlib import Path

from .line_watch import APPLE_EPOCH, sender_info

DEFAULT_MIRROR = (Path.home() / 'Library/Group Containers/group.com.apple.UserNotifications'
                  / 'Library/UserNotifications/Remote/default')
LINE_ID = 'jp.naver.line'


def unpack(data):
    """Resolve common Foundation value types without loading archived classes."""
    if not isinstance(data, dict) or '$objects' not in data:
        return data
    objects = data['$objects']
    if not isinstance(objects, list) or len(objects) > 200000:
        raise ValueError('iPhone 通知封存格式無法解析')
    cache, visiting = {}, set()
    def resolve(item, depth=0):
        if depth > 70:
            return None
        if isinstance(item, plistlib.UID) or isinstance(item, dict) and set(item) == {'CF$UID'}:
            n = item.data if isinstance(item, plistlib.UID) else item['CF$UID']
            if not isinstance(n, int) or n == 0 or not 0 <= n < len(objects) or n in visiting:
                return None
            if n not in cache:
                visiting.add(n)
                cache[n] = resolve(objects[n], depth+1)
                visiting.remove(n)
            return cache[n]
        if isinstance(item, list):
            return [resolve(v, depth+1) for v in item]
        if not isinstance(item, dict):
            return item
        if 'NS.keys' in item and 'NS.objects' in item:
            keys = resolve(item['NS.keys'], depth+1)
            values = resolve(item['NS.objects'], depth+1)
            return {k:v for k,v in zip(keys,values) if isinstance(k,str)}
        if 'NS.objects' in item:
            return resolve(item['NS.objects'], depth+1)
        if 'NS.time' in item:
            return resolve(item['NS.time'], depth+1)
        if 'NS.uuidbytes' in item:
            raw = resolve(item['NS.uuidbytes'], depth+1)
            return str(uuid.UUID(bytes=raw)) if isinstance(raw,bytes) and len(raw)==16 else None
        if 'NS.string' in item:
            return resolve(item['NS.string'], depth+1)
        return {k:resolve(v,depth+1) for k,v in item.items() if k != '$class'}
    top = data.get('$top', {})
    return resolve(top.get('root', next(iter(top.values()), None)))


def load(path):
    with path.open('rb') as f:
        data=f.read(16*1024*1024+1)
    if len(data)>16*1024*1024:
        raise ValueError('iPhone 通知封存超過讀取上限')
    return unpack(plistlib.loads(data))


def dictionaries(item):
    if isinstance(item, dict):
        yield item
        for value in item.values():
            yield from dictionaries(value)
    elif isinstance(item, list):
        for value in item:
            yield from dictionaries(value)


def guid(value):
    if not isinstance(value, str):
        return None
    try:
        key = uuid.UUID(value)
        if str(key).casefold() == value.casefold():
            return str(key)
    except ValueError:
        pass
    return None


def line_directories(index):
    found = set()
    for fields in dictionaries(index):
        for k,v in fields.items():
            if k.casefold() == LINE_ID:
                if isinstance(v,dict):
                    found.update(filter(None,(guid(x) for x in v.values())))
                elif guid(v):
                    found.add(guid(v))
            if isinstance(v,str) and v.casefold() == LINE_ID:
                if guid(k):
                    found.add(guid(k))
                elif k.casefold() in {'bundleidentifier','bundleid','sectionidentifier','appidentifier'}:
                    candidates = {guid(x) for x in fields.values() if guid(x)}
                    if len(candidates) == 1:
                        found.update(candidates)
    return found


def first_text(fields, *keys):
    for key in keys:
        text = fields.get(key)
        if isinstance(text, dict):
            text = text.get('NSString')
        if isinstance(text, str) and text.strip():
            return text
    return None


def make_event(fields):
    title = first_text(fields,'AppNotificationTitle')
    subtitle = first_text(fields,'AppNotificationSubtitle','AppNotificationSubTitle')
    body = first_text(fields,'AppNotificationMessage','AppNotificationBody')
    if not (title or subtitle or body):
        return None
    date = fields.get('AppNotificationCreationDate', fields.get('AppNotificationDate'))
    try:
        if isinstance(date,dt.datetime):
            timestamp = date if date.tzinfo else date.replace(tzinfo=dt.timezone.utc)
        else:
            timestamp = APPLE_EPOCH + dt.timedelta(seconds=float(date))
        stamp = timestamp.astimezone().isoformat()
    except (ValueError,TypeError,OverflowError):
        stamp = None
    sender, evidence = sender_info(fields,LINE_ID,title)
    conversation = first_text(fields,'AppNotificationConversationName','groupName','conversationName')
    # iPhone mirror on macOS 26.5.2 (25F84) uses separate fields. Brackets
    # in a title here belong to the sender's display name.
    if title and subtitle and title.strip() != subtitle.strip():
        if not sender:
            sender, evidence = title.strip(), 'iPhone LINE 通知標題（依標題與副標題版面判讀）'
        if not conversation:
            conversation = subtitle.strip()
    identifier = first_text(fields,'AppNotificationIdentifier','AppNotificationRecordID','AppNotificationID',
                            'AppNotificationUniversalIdentifier','AppNotificationRequestIdentifier')
    if not identifier:
        parts=[stamp,title,subtitle,body]
        identifier=hashlib.sha256(json.dumps(parts,ensure_ascii=False).encode()).hexdigest()
    event={'id':None,'app':LINE_ID,'app_name':'LINE','registered_app':LINE_ID,'payload_app':LINE_ID,
           'time':stamp,'sender':sender,'sender_source':evidence,'conversation':conversation,
           'title':title,'subtitle':subtitle,'body':body}
    return 'iphone/'+LINE_ID+'/'+identifier,event


class Mirror:
    def __init__(self, root=DEFAULT_MIRROR):
        self.root = root
        self.index_version = None
        self.targets = set()
        self.files = {}
        self.counts = {}
        self.active = {}

    def reset(self):
        self.index_version = None
        self.targets.clear()
        self.files.clear()
        self.counts.clear()
        self.active.clear()

    @staticmethod
    def version(path):
        s=path.stat()
        return s.st_ino,s.st_mtime_ns,s.st_size

    def read(self):
        index=self.root/'Library.plist'
        try:
            version=self.version(index)
        except FileNotFoundError:
            self.reset()
            return [],'missing'
        if self.index_version != version:
            self.targets=line_directories(load(index))
            self.index_version=version
        if not self.targets:
            self.active.clear()
            self.files.clear()
            self.counts.clear()
            return [],'line_unregistered'
        events=[]
        existing=set()
        for guid_value in self.targets:
            directory=self.root/guid_value.upper()
            if not directory.exists():
                directory=self.root/guid_value
            path=directory/'DeliveredNotifications.plist'
            try:
                version=self.version(path)
            except FileNotFoundError:
                self.files.pop(path,None)
                self.counts.pop(path,None)
                self.active.pop(path,None)
                continue
            existing.add(path)
            if self.files.get(path)==version:
                continue
            records=load(path)
            items = dict(item for fields in dictionaries(records) if (item := make_event(fields)))
            events.extend(items.items())
            self.files[path]=version
            self.counts[path]=len(items)
            self.active[path]=items
        for path in self.files.keys() - existing:
            self.files.pop(path)
            self.counts.pop(path, None)
        self.active = {path: items for path, items in self.active.items() if path in existing}
        if not existing:
            return events,'no_deliveries'
        return events,'active' if any(self.counts.get(p,0) for p in existing) else 'no_previews'
