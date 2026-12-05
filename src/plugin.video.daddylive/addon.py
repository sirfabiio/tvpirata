# -*- coding: utf-8 -*-
'''
***********************************************************
*
* @file addon.py
* @package script.module.thecrew
*
* Created on 2024-03-08.
* Copyright 2024 by The Crew. All rights reserved.
*
* @license GNU General Public License, version 3 (GPL-3.0)
*
********************************************************cm*
'''

import re
import os
import sys
import json
import html
import requests
from urllib.parse import urlencode, unquote, parse_qsl, quote_plus, urljoin
from datetime import datetime, timezone, timedelta
import time
import xbmc
import xbmcvfs
import xbmcgui
import xbmcplugin
import xbmcaddon

addon = xbmcaddon.Addon(id='plugin.video.daddylive')
sys.path.insert(0, os.path.join(xbmcvfs.translatePath(addon.getAddonInfo('path')), 'resources', 'lib'))
import resolver  # noqa: E402
import proxy     # noqa: E402

addon_url = sys.argv[0]
addon_handle = int(sys.argv[1])
params = dict(parse_qsl(sys.argv[2][1:]))

UA = resolver.UA
FANART = addon.getAddonInfo('fanart')
ICON = addon.getAddonInfo('icon')

DEFAULT_BASEURL = 'https://thedaddy.li/'
CACHE_EXPIRY = 12 * 60 * 60

def log(msg):
    logpath = xbmcvfs.translatePath('special://logpath/')
    filename = 'daddylive.log'
    log_file = os.path.join(logpath, filename)
    try:
        if isinstance(msg, str):
            _msg = f'\n    {msg}'
        else:
            _msg = f'\n    {repr(msg)}'
        if not os.path.exists(log_file):
            with open(log_file, 'w', encoding='utf-8'):
                pass
        with open(log_file, 'a', encoding='utf-8') as f:
            line = '[{} {}]: {}'.format(datetime.now().date(), str(datetime.now().time())[:8], _msg)
            f.write(line.rstrip('\r\n') + '\n')
    except Exception as e:
        try:
            xbmc.log(f'[ Daddylive ] Logging Failure: {e}', 2)
        except:
            pass

def get_active_base():
    """Site address from the 'base_url' setting (default https://thedaddy.li/)."""
    base = (addon.getSetting('base_url') or '').strip() or DEFAULT_BASEURL
    if not base.startswith('http'):
        base = 'https://' + base
    if not base.endswith('/'):
        base += '/'
    return base

def abs_url(path: str) -> str:
    return urljoin(get_active_base(), path.lstrip('/'))

def should_cache_url(url: str) -> bool:
    if 'watch.php' in url:
        return False
    return 'index.php' in url or '24-7-channels.php' in url

def fetch_page(url, use_cache=True):
    """GET a page directly from the site, with a browser User-Agent and Referer."""
    should_cache = use_cache and should_cache_url(url)
    cached = {}
    if should_cache:
        saved = addon.getSetting('proxy_cache')
        if saved:
            try:
                cached = json.loads(saved)
            except Exception:
                cached = {}
        entry = cached.get(url)
        if isinstance(entry, dict) and time.time() - entry.get('timestamp', 0) < CACHE_EXPIRY:
            return entry.get('data', '')
    try:
        resp = requests.get(url, headers={'User-Agent': UA, 'Referer': get_active_base()}, timeout=15)
        resp.raise_for_status()
        text = resp.text
    except Exception as e:
        log(f"[fetch_page] failed: {url} error={e}")
        return ''
    if should_cache:
        cached = {k: v for k, v in cached.items() if k.startswith(get_active_base())}
        cached[url] = {'timestamp': int(time.time()), 'data': text}
        try:
            addon.setSetting('proxy_cache', json.dumps(cached))
        except Exception as e:
            log(f"[fetch_page] Failed to save cache: {e}")
    return text

def uk_utc_offset(day):
    """UK is UTC+1 between the last Sunday of March and the last Sunday of October (01:00 UTC)."""
    def last_sunday(year, month):
        d = datetime(year, month + 1, 1) - timedelta(days=1)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    start = last_sunday(day.year, 3).replace(hour=1)
    end = last_sunday(day.year, 10).replace(hour=1)
    return timedelta(hours=1) if start <= day < end else timedelta(0)

def get_local_time(uk_time_str):
    """The schedule's data-time is UK time; show it in the device's local time."""
    if not uk_time_str:
        return ''
    try:
        now = datetime.utcnow()
        t = datetime.strptime(uk_time_str, '%H:%M').replace(year=now.year, month=now.month, day=now.day)
        utc = (t - uk_utc_offset(t)).replace(tzinfo=timezone.utc)
        local_time = utc.astimezone()
        if addon.getSetting('time_format') == '1':
            return local_time.strftime('%H:%M')
        return local_time.strftime('%I:%M %p').lstrip('0')
    except Exception as e:
        log(f"Failed to convert time: {e}")
        return uk_time_str or ''


def build_url(query):
    return addon_url + '?' + urlencode(query)

def addDir(title, dir_url, is_folder=True, logo=None):
    li = xbmcgui.ListItem(title)
    clean_plot = re.sub(r'<[^>]+>', '', title)
    labels = {'title': title, 'plot': clean_plot, 'mediatype': 'video'}
    if getKodiversion() < 20:
        li.setInfo("video", labels)
    else:
        infotag = li.getVideoInfoTag()
        infotag.setMediaType(labels.get("mediatype", "video"))
        infotag.setTitle(labels.get("title", "Daddylive"))
        infotag.setPlot(labels.get("plot", labels.get("title", "Daddylive")))

    logo = logo or ICON
    li.setArt({'thumb': logo, 'poster': logo, 'banner': logo, 'icon': logo, 'fanart': FANART})
    li.setProperty("IsPlayable", 'false' if is_folder else 'true')
    xbmcplugin.addDirectoryItem(handle=addon_handle, url=dir_url, listitem=li, isFolder=is_folder)


def closeDir():
    xbmcplugin.endOfDirectory(addon_handle)

def getKodiversion():
    try:
        return int(xbmc.getInfoLabel("System.BuildVersion")[:2])
    except:
        return 18

def Main_Menu():
    menu = [
        ['[B][COLOR gold]CANAIS PORTUGUESES[/COLOR][/B]', 'pt', None],
        ['[B][COLOR gold]LIVE SPORTS SCHEDULE[/COLOR][/B]', 'sched', None],
        ['[B][COLOR gold]LIVE TV CHANNELS[/COLOR][/B]', 'live_tv', None],
        ['[B][COLOR gold]SEARCH EVENTS SCHEDULE[/COLOR][/B]', 'search', None],
        ['[B][COLOR gold]SEARCH LIVE TV CHANNELS[/COLOR][/B]', 'search_channels', None],
        ['[B][COLOR gold]REFRESH CATEGORIES[/COLOR][/B]', 'refresh_sched', None],
        ['[B][COLOR gold]SITE ADDRESS (SETTINGS)[/COLOR][/B]', 'settings', None],
    ]

    for title, mode_name, logo in menu:
        addDir(title, build_url({'mode': 'menu', 'serv_type': mode_name}), True, logo=logo)

    closeDir()

# ------------------------------------------------------------------ schedule
EVENT_RX = re.compile(
    r'<div\s+class="schedule__event">.*?'
    r'<span\s+class="schedule__time"[^>]*data-time="([^"]+)"[^>]*>.*?</span>\s*'
    r'<span\s+class="schedule__eventTitle">\s*(.*?)\s*</span>.*?'
    r'<div\s+class="schedule__channels">(.*?)</div>',
    re.IGNORECASE | re.DOTALL)
CHANNEL_RX = re.compile(r'<a[^>]+href="([^"]*watch\.php\?id=\d+[^"]*)"(?:[^>]*?\stitle="([^"]*)")?[^>]*>(.*?)</a>',
                        re.IGNORECASE | re.DOTALL)

def parse_schedule(html_text):
    """Events of the main schedule: [{'time','title','day','category','channels':[{channel_name,channel_id}]}]."""
    cut = re.search(r'<h2\s+class="collapsible-header\b', html_text, re.IGNORECASE)
    if cut:
        html_text = html_text[:cut.start()]
    marks = []
    for m in re.finditer(r'class="schedule__dayTitle">\s*(.*?)\s*</div>', html_text, re.S):
        marks.append((m.start(), 'day', html.unescape(m.group(1))))
    for m in re.finditer(r'class="schedule__catHeader".*?<div class="card__meta">\s*(.*?)\s*</div>', html_text, re.S):
        marks.append((m.start(), 'category', html.unescape(m.group(1))))
    marks.sort()

    events = []
    for m in EVENT_RX.finditer(html_text):
        ctx = {'day': '', 'category': ''}
        for pos, kind, value in marks:
            if pos > m.start():
                break
            ctx[kind] = value
        chans = []
        for href, title_attr, link_text in CHANNEL_RX.findall(m.group(3)):
            cid = resolver.channel_id_from(href)
            name = html.unescape((title_attr or re.sub(r'<[^>]+>', '', link_text)).strip())
            if cid:
                chans.append({'channel_name': name, 'channel_id': cid})
        events.append({'time': m.group(1).strip(),
                       'title': html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip(),
                       'day': ctx['day'], 'category': ctx['category'], 'channels': chans})
    return events

def getCategTrans():
    schedule_url = abs_url('index.php')
    try:
        html_text = fetch_page(schedule_url)
        m = re.search(r'<div[^>]+class="filters"[^>]*>(.*?)</div>', html_text, re.IGNORECASE | re.DOTALL)
        if not m:
            log("getCategTrans(): filters block not found")
            return []

        block = m.group(1)
        anchors = re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.IGNORECASE | re.DOTALL)
        if not anchors:
            log("getCategTrans(): no <a> items in filters block")
            return []

        categs = []
        seen = set()
        for href, text_content in anchors:
            name = html.unescape(re.sub(r'\s+', ' ', text_content)).strip()
            if not name or name.lower() == 'all':
                continue
            if name in seen:
                continue
            seen.add(name)
            categs.append((name, '[]'))

        return categs
    except Exception as e:
        xbmcgui.Dialog().ok("Error", f"Error fetching category data: {e}")
        log(f'index parse fail: url={schedule_url} err={e}')
        return []

def Menu_Trans():
    categs = getCategTrans()
    if not categs:
        return
    for categ_name, _ in categs:
        addDir(categ_name, build_url({'mode': 'showChannels', 'trType': categ_name}))
    closeDir()

def ShowChannels(categ, channels_list):
    for item in channels_list:
        title = item.get('title')
        addDir(title, build_url({'mode': 'trList', 'trType': categ, 'channels': json.dumps(item.get('channels'))}), True)
    closeDir()

def getTransData(categ):
    try:
        html_text = fetch_page(abs_url('index.php?cat=' + quote_plus(categ)))
        trns = []
        for ev in parse_schedule(html_text):
            if ev['channels']:
                title = f'[COLOR gold]{get_local_time(ev["time"])}[/COLOR] {ev["title"]}'
                trns.append({'title': title, 'channels': ev['channels']})
        return trns
    except Exception as e:
        log(f'getTransData error for categ={categ}: {e}')
        return []

def TransList(categ, channels):
    for channel in channels:
        channel_title = html.unescape(channel.get('channel_name'))
        channel_id = str(channel.get('channel_id', '')).strip()
        if not channel_id:
            continue
        addDir(channel_title, build_url({'mode': 'trLinks', 'trData': json.dumps({'channels': [{'channel_name': channel_title, 'channel_id': channel_id}]})}), False)
    closeDir()

def getSource(trData):
    try:
        data = json.loads(unquote(trData))
        channels_data = data.get('channels')
        if channels_data and isinstance(channels_data, list):
            cid = resolver.channel_id_from(channels_data[0].get('channel_id', ''))
            if not cid:
                return
            xbmcplugin.setContent(addon_handle, 'videos')
            PlayStream(cid, channels_data[0].get('channel_name'))
    except Exception as e:
        log(f'getSource failed: {e}')

# ------------------------------------------------------------- 24/7 channels
def list_gen():
    for href, name in channels():
        addDir(name, build_url({'mode': 'play', 'url': abs_url(href)}), False)
    closeDir()

def channels():
    resp = fetch_page(abs_url('24-7-channels.php'))
    card_rx = re.compile(
        r'<a\s+class="card"[^>]*?href="(?P<href>[^"]+)"[^>]*?data-title="(?P<data_title>[^"]*)"[^>]*>'
        r'.*?<div\s+class="card__title">\s*(?P<title>.*?)\s*</div>'
        r'.*?ID:\s*(?P<id>\d+)\s*</div>'
        r'.*?</a>',
        re.IGNORECASE | re.DOTALL
    )

    items = []
    adult_ok = show_adult()
    for m in card_rx.finditer(resp):
        href_rel = m.group('href').strip()
        title_dom = html.unescape(m.group('title').strip())
        title_attr = html.unescape(m.group('data_title').strip())
        name = title_dom or title_attr

        is_adult = '18+' in name.upper() or 'XXX' in name.upper()
        if is_adult and not adult_ok:
            continue

        name = re.sub(r'^\s*\d+(?=[A-Za-z])', '', name).strip()
        items.append([href_rel, name])

    return items

PT_RX = re.compile(r'portugal|\bPT\b', re.IGNORECASE)

def pt_channels():
    """Every 24/7 channel the site lists as Portuguese ('... Portugal' / '... PT')."""
    return sorted((c for c in channels() if PT_RX.search(c[1])), key=lambda c: c[1].lower())

def Menu_PT():
    addDir('[B][COLOR gold]Eventos de hoje em canais portugueses[/COLOR][/B]', build_url({'mode': 'pt_events'}), True)
    for href, name in pt_channels():
        addDir(name, build_url({'mode': 'play', 'url': abs_url(href)}), False)
    closeDir()

def PT_Events():
    """Schedule events broadcast on at least one Portuguese channel (only those channels are listed)."""
    pt_ids = {resolver.channel_id_from(h) for h, _ in pt_channels()}
    for ev in parse_schedule(fetch_page(abs_url('index.php'))):
        chans = [c for c in ev['channels'] if c['channel_id'] in pt_ids or PT_RX.search(c['channel_name'])]
        if chans:
            title = f'[COLOR gold]{get_local_time(ev["time"])}[/COLOR] {ev["title"]}'
            addDir(title, build_url({'mode': 'trList', 'trType': 'pt', 'channels': json.dumps(chans)}), True)
    closeDir()

def show_adult():
    """Return True if adult content is enabled in settings"""
    try:
        return addon.getSettingBool('show_adult')
    except Exception:
        return addon.getSetting('show_adult') == 'true'

# ------------------------------------------------------------------ playback
def PlayStream(link, name=None):
    cid = resolver.channel_id_from(link)
    if not cid:
        log(f'[PlayStream] No channel id in {link}')
        xbmcplugin.setResolvedUrl(addon_handle, False, xbmcgui.ListItem())
        return
    log(f'[PlayStream] channel id {cid}')
    try:
        src = resolver.resolve(get_active_base(), cid, log=log)
    except Exception as e:
        log(f'[PlayStream] resolve failed: {e}')
        xbmcgui.Dialog().notification("TV Pirata", "Stream not available", ICON, 4000)
        xbmcplugin.setResolvedUrl(addon_handle, False, xbmcgui.ListItem())
        return

    def refresher():
        return resolver.resolve(get_active_base(), cid, session=src['session'], log=log,
                                prefer=src.get('player_page'))

    stream = proxy.Stream(src, src['session'], log=log, refresher=refresher)
    server = proxy.LocalProxy(stream).start()
    log(f'[PlayStream] {src["m3u8"]} via {server.url}')

    liz = xbmcgui.ListItem(name or f'Channel {cid}', path=server.url)
    liz.setProperty('inputstream', 'inputstream.adaptive')
    liz.setProperty('inputstream.adaptive.manifest_type', 'hls')
    liz.setMimeType('application/vnd.apple.mpegurl')
    liz.setContentLookup(False)
    liz.setProperty('IsPlayable', 'true')
    xbmcplugin.setResolvedUrl(addon_handle, True, liz)

    # keep this process (and the proxy thread) alive while the video plays
    player = xbmc.Player()
    monitor = xbmc.Monitor()
    try:
        started = False
        deadline = time.time() + 90      # time allowed until playback starts
        idle_since = None
        while not monitor.abortRequested():
            if player.isPlaying():
                started, idle_since = True, None
            else:
                # tolerate short gaps (buffering, stream switches): stop only after
                # 8 s without playback once started, or if it never started
                idle_since = idle_since or time.time()
                if (started and time.time() - idle_since > 8) or (not started and time.time() > deadline):
                    break
            if monitor.waitForAbort(1):
                break
    finally:
        server.stop()
        log('[PlayStream] proxy stopped')

def Search_Events():
    keyboard = xbmcgui.Dialog().input("Enter search term", type=xbmcgui.INPUT_ALPHANUM)
    if not keyboard or keyboard.strip() == '':
        return
    term = keyboard.lower().strip()

    try:
        seen = set()
        for ev in parse_schedule(fetch_page(abs_url('index.php'))):
            if term not in ev['title'].lower() or ev['title'] in seen or not ev['channels']:
                continue
            seen.add(ev['title'])
            title = f'[COLOR gold]{get_local_time(ev["time"])}[/COLOR] {ev["title"]}'
            addDir(title, build_url({'mode': 'trList', 'trType': 'search', 'channels': json.dumps(ev['channels'])}), True)
        closeDir()
    except Exception as e:
        log(f'Search_Events error: {e}')

def Search_Channels():
    keyboard = xbmcgui.Dialog().input("Enter channel name", type=xbmcgui.INPUT_ALPHANUM)
    if not keyboard or keyboard.strip() == '':
        return
    term = keyboard.lower().strip()
    for href, title in channels():
        if term in title.lower():
            addDir(title, build_url({'mode': 'play', 'url': abs_url(href)}), False)
    closeDir()


def router():
    if not params.get('mode'):
        Main_Menu()
        return
    mode = params.get('mode')

    if mode == 'menu':
        servType = params.get('serv_type')
        if servType == 'pt':
            Menu_PT()
        elif servType == 'sched':
            Menu_Trans()
        elif servType == 'live_tv':
            list_gen()
        elif servType == 'search':
            Search_Events()
        elif servType == 'search_channels':
            Search_Channels()
        elif servType == 'refresh_sched':
            addon.setSetting('proxy_cache', '')
            xbmc.executebuiltin('Container.Refresh')
        elif servType == 'settings':
            addon.openSettings()

    elif mode == 'pt_events':
        PT_Events()

    elif mode == 'showChannels':
        transType = params.get('trType')
        ShowChannels(transType, getTransData(transType))

    elif mode == 'trList':
        transType = params.get('trType')
        TransList(transType, json.loads(params.get('channels')))

    elif mode == 'trLinks':
        getSource(params.get('trData'))

    elif mode == 'play':
        PlayStream(params.get('url'))


if __name__ == '__main__':
    router()
