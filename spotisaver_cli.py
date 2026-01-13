#!/usr/bin/env python3
"""
spotisaver_cli.py

Minimal CLI tool that reproduces the non-UI tasks from the provided index.js:
- sanitize filenames
- format durations
- load playlist JSON (from local file or URL)
- export playlist to TXT
- download a single track (POST to server endpoint)
- request playlist download (POST to server endpoint) and optionally start heartbeat

This script intentionally keeps endpoints configurable to match the server used
by the original JS (the JS uses endpoints under /api/...).

Usage examples:
  python spotisaver_cli.py --playlist-json playlist.json --export-txt out.txt
  python spotisaver_cli.py --playlist-json playlist.json --download-track 0 --base-url https://example.com
  python spotisaver_cli.py --playlist-json playlist.json --download-all --base-url https://example.com

The script requires the `requests` package.
Install with: pip install requests
"""

from __future__ import annotations
import argparse
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import random
from urllib.parse import urlparse

USER_IP = "157.20.222.110"

# Default headers used for all HTTP requests (match browser headers used in the original JS)
DEFAULT_HEADERS = {
    'accept': '*/*',
    'accept-language': 'en-US,en;q=0.8',
    'priority': 'u=1, i',
    'referer': 'https://spotisaver.net/',
    'sec-ch-ua': '"Chromium";v="142", "Brave";v="142", "Not_A Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'empty',
    'sec-fetch-mode': 'cors',
    'sec-fetch-site': 'same-origin',
    'sec-gpc': '1',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36'
}


def _generate_random_ip() -> str:
    return f"{random.randint(1,255)}.{random.randint(0,255)}.{random.randint(0,255)}.{random.randint(1,254)}"


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:"*?<>|]+', '', name)


def _contains_cjk(s: str) -> bool:
    return any('\u4e00' <= ch <= '\u9fff' for ch in s)


def fix_mojibake(s: Optional[str]) -> str:
    if not s:
        return ''
    if not isinstance(s, str):
        s = str(s)
    # If already contains CJK, assume it's fine
    if _contains_cjk(s):
        return s
    # Heuristic: if string contains many Latin-1 high chars, try re-decoding
    if re.search(r'[\u00C0-\u00FF]', s):
        try:
            candidate = s.encode('latin-1').decode('utf-8')
            if _contains_cjk(candidate):
                return candidate
        except Exception:
            pass
    # Common mojibake markers (Ã, Â, â)
    if any(x in s for x in ('Ã', 'Â', 'â', 'ï', '»')):
        try:
            candidate = s.encode('latin-1').decode('utf-8')
            if _contains_cjk(candidate):
                return candidate
        except Exception:
            pass
    # Nothing obvious — return original
    return s


def format_duration(ms: int) -> str:
    minutes = ms // 60000
    seconds = (ms % 60000) // 1000
    return f"{minutes}:{seconds:02d}"


def is_spotify_input(value: str) -> bool:
    if not value:
        return False
    return 'spotify' in value or re.fullmatch(r'[A-Za-z0-9]{22}', value) is not None


def is_youtube_input(value: str) -> bool:
    if not value:
        return False
    lower = value.lower()
    has_host = 'youtube.com' in lower or 'youtu.be' in lower or 'music.youtube.com' in lower
    is_id = re.fullmatch(r'[A-Za-z0-9_-]{11}', value) is not None
    return has_host or is_id


def load_playlist_from_file(path: str) -> Dict[str, Any]:
    # Try common encodings to robustly load JSON files with non-ASCII titles
    encodings = ['utf-8', 'utf-8-sig', 'utf-16', 'latin-1']
    for enc in encodings:
        try:
            with open(path, 'r', encoding=enc) as f:
                return json.load(f)
        except Exception:
            continue
    # Fallback: read bytes and decode with replacement to avoid decode errors
    with open(path, 'rb') as f:
        text = f.read().decode('utf-8', errors='replace')
    return json.loads(text)


def load_playlist_from_url(url: str, base_url: Optional[str] = None) -> Dict[str, Any]:
    """Load playlist JSON from a Spotify open URL or arbitrary URL.

    If a Spotify open URL is provided, convert it to the Spotisaver API
    endpoint and request that. Otherwise perform a GET on the provided URL.

    This function forces UTF-8 decoding and falls back to a replacement-decode
    if the server advertises a wrong encoding, which prevents mojibake for
    Japanese titles.
    """
    parsed = urlparse(url)

    # Helper to GET and parse JSON forcing UTF-8
    def _get_json_for(u: str) -> Dict[str, Any]:
        r = requests.get(u, headers=DEFAULT_HEADERS, timeout=30)
        r.raise_for_status()
        try:
            r.encoding = 'utf-8'
            return r.json()
        except Exception:
            text = r.content.decode('utf-8', errors='replace')
            return json.loads(text)

    # Detect Spotify open links and extract type/id
    if 'open.spotify.com' in parsed.netloc or 'spotify' in url:
        parts = parsed.path.split('/')
        if len(parts) >= 3:
            type_part = parts[1]
            id_part = parts[2].split('?')[0]
            path = f"/api/get_playlist.php?id={id_part}&type={type_part}&lang=en"
            api_url = _resolve_endpoint(base_url, path)
            print(f"Resolving Spotify URL -> {api_url}")
            return _get_json_for(api_url)

    # Fallback: request the provided URL directly
    return _get_json_for(url)


def export_txt(playlist: Dict[str, Any], out_path: str) -> None:
    tracks = playlist.get('tracks', [])
    lines = []
    for i, track in enumerate(tracks):
        artists = [fix_mojibake(a) for a in track.get('artists', [])]
        name = fix_mojibake(track.get('name', ''))
        lines.append(f"{i+1}. {', '.join(artists)} - {name}")
    Path(out_path).write_text('\n'.join(lines), encoding='utf-8')
    print(f"Exported {len(lines)} lines to {out_path}")


def _resolve_endpoint(base_url: Optional[str], path: str) -> str:
    if base_url and path.startswith('/'):
        return base_url.rstrip('/') + path
    return path


def download_blob_response(resp: requests.Response, filename: str, out_dir: str = '.') -> str:
    out_dir_path = Path(out_dir)
    out_dir_path.mkdir(parents=True, exist_ok=True)
    out_file = out_dir_path / sanitize_filename(filename)
    with open(out_file, 'wb') as f:
        for chunk in resp.iter_content(chunk_size=8192):
            if chunk:
                f.write(chunk)
    return str(out_file)


def download_track(playlist: Dict[str, Any], index: int, base_url: Optional[str], download_track_endpoint: str, out_dir: Optional[str] = None, max_retries: int = 3, backoff_base: float = 1.0) -> None:
    tracks: List[Dict[str, Any]] = playlist.get('tracks', [])
    if index < 0 or index >= len(tracks):
        raise IndexError('Track index out of range')
    track = tracks[index]

    global USER_IP

    endpoint = _resolve_endpoint(base_url, download_track_endpoint)
    payload = {
        'track': track,
        'download_dir': 'downloads',
        'filename_tag': 'SPOTISAVER',
        'user_ip': USER_IP,
        'is_premium': True,
    }

    # Attempt POST with retry if server responds 429 Too Many Requests
    # retry/backoff parameters passed in as args
    attempts = 0
    resp = None
    while attempts < max_retries:
        print(f"POST -> {endpoint} (requesting track download) attempt={attempts+1})")
        resp = requests.post(endpoint, json=payload, headers=DEFAULT_HEADERS, stream=True, timeout=120)
        try:
            resp.raise_for_status()
            break
        except requests.HTTPError as e:
            status = None
            try:
                status = e.response.status_code if e.response is not None else None
            except Exception:
                status = None
            if status == 429:
                attempts += 1
                # rotate USER_IP and retry
                new_ip = _generate_random_ip()
                USER_IP = new_ip
                payload['user_ip'] = USER_IP
                print(f"Received 429 Too Many Requests — rotating USER_IP to {USER_IP} and retrying (attempt {attempts}/{max_retries})")
                # exponential-ish backoff using backoff_base
                time.sleep(backoff_base * (1 + attempts * 0.5))
                continue
            # not a 429 — try to print json if present and re-raise
            try:
                print('Server returned error JSON:', resp.json())
            except Exception:
                print('Server error, status:', getattr(resp, 'status_code', 'unknown'))
            raise

    # If we exhausted retries and still got 429, raise
    if resp is not None and getattr(resp, 'status_code', None) == 429:
        raise RuntimeError('Too many requests (429) received from server after retries')

    content_type = resp.headers.get('Content-Type', '')
    # If server returned JSON (debug mode), try reading it
    if 'application/json' in content_type:
        data = resp.json()
        if data.get('error'):
            raise RuntimeError('Server error: ' + str(data.get('error')))
        # If JSON provides download_url
        if data.get('download_url'):
            dl_url = data['download_url']
            print('Downloading from URL provided by server:', dl_url)
            r2 = requests.get(dl_url, headers=DEFAULT_HEADERS, stream=True, timeout=120)
            r2.raise_for_status()
            filename = fix_mojibake(data.get('filename')) if data.get('filename') else f"{index+1} - {fix_mojibake(track.get('name', 'track'))}.mp3"
            saved = download_blob_response(r2, filename, out_dir or '.')
            print('Saved to', saved)
            return
        else:
            print('JSON response but no download_url found:', data)
            return

    # Otherwise assume binary file stream
    # Attempt to extract filename from Content-Disposition
    cd = resp.headers.get('Content-Disposition', '')
    filename = None
    m = re.search(r'filename=\"?([^\";]+)\"?', cd)
    if m:
        filename = fix_mojibake(m.group(1))
    if not filename:
        artist = fix_mojibake((track.get('artists', ['unknown'])[0]))
        name = fix_mojibake(track.get('name', 'track'))
        filename = f"{index+1} - {artist} - {name}.mp3"

    saved = download_blob_response(resp, filename, out_dir or '.')
    print('Saved to', saved)


def start_heartbeat(task_id: str, base_url: Optional[str], heartbeat_endpoint: str, stop_event: threading.Event) -> threading.Thread:
    endpoint = _resolve_endpoint(base_url, heartbeat_endpoint)

    def run():
        print(f"Heartbeat thread started for task {task_id}")
        # initial start
        payload = {'action': 'start', 'task_id': task_id, 'user_ip': USER_IP, 'visitor_id': None}
        try:
            requests.post(endpoint, json=payload, headers=DEFAULT_HEADERS, timeout=10)
        except Exception as e:
            print('Heartbeat start error:', e)

        while not stop_event.wait(13):
            try:
                requests.post(endpoint, json={'action': 'beat', 'task_id': task_id, 'user_ip': USER_IP}, headers=DEFAULT_HEADERS, timeout=10)
            except Exception as e:
                print('Heartbeat error:', e)

        try:
            requests.post(endpoint, json={'action': 'stop', 'task_id': task_id, 'user_ip': USER_IP, 'status': 'completed'}, headers=DEFAULT_HEADERS, timeout=10)
        except Exception:
            pass

        print('Heartbeat thread stopped')

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def request_playlist_download(playlist: Dict[str, Any], base_url: Optional[str], download_playlist_endpoint: str, create_zip_endpoint: Optional[str], heartbeat_endpoint: str = '/api/heartbeat.php') -> None:
    endpoint = _resolve_endpoint(base_url, download_playlist_endpoint)
    total = len(playlist.get('tracks', []))
    request_data = {
        'playlist_url': playlist.get('playlist_info', {}).get('external_url'),
        'tracks': playlist.get('tracks', []),
        'user_ip': USER_IP,
        'is_premium': True,
        'playlist_name': playlist.get('playlist_info', {}).get('name')
    }
    print(f"POST -> {endpoint} (requesting playlist download, {total} tracks)")
    resp = requests.post(endpoint, json=request_data, headers=DEFAULT_HEADERS, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    if data.get('error'):
        raise RuntimeError('Server error: ' + str(data.get('error')))
    task_id = data.get('task_id')
    print('Server returned task_id:', task_id)

    if not task_id:
        print('No task_id provided by server; response:', data)
        return

    # Start heartbeat until user stops or until ZIP creation requested
    stop_event = threading.Event()
    hb_thread = start_heartbeat(task_id, base_url, heartbeat_endpoint, stop_event)

    try:
        # Simple polling for ZIP creation if create_zip_endpoint provided
        if create_zip_endpoint:
            zip_ep = _resolve_endpoint(base_url, create_zip_endpoint)
            print('Requesting ZIP creation at', zip_ep)
            zresp = requests.post(zip_ep, json={'playlist_url': request_data['playlist_url'], 'task_id': task_id, 'lang': 'en'}, headers=DEFAULT_HEADERS, timeout=60)
            try:
                zresp.raise_for_status()
                zdata = zresp.json()
                if zdata.get('zip_url'):
                    print('ZIP available at:', zdata['zip_url'])
                else:
                    print('ZIP creation response:', zdata)
            except Exception as e:
                print('ZIP creation error:', e)
        else:
            print('No create_zip_endpoint configured; leaving heartbeat running until manual stop (Ctrl+C)')
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        print('\nInterrupted by user — stopping heartbeat')
    finally:
        stop_event.set()
        hb_thread.join(timeout=5)


def download_all_tracks(playlist: Dict[str, Any], base_url: Optional[str], download_track_endpoint: str, out_root: str = 'downloads', skip_existing: bool = False, max_retries: int = 3, backoff_base: float = 1.0) -> None:
    """Download every track in `playlist` sequentially into a folder named by playlist id under `out_root`."""
    tracks = playlist.get('tracks', [])
    info = playlist.get('playlist_info', {})
    playlist_id = info.get('id') or sanitize_filename(info.get('name', 'playlist'))
    dest_dir = Path(out_root) / sanitize_filename(str(playlist_id))
    dest_dir.mkdir(parents=True, exist_ok=True)

    total = len(tracks)
    print(f"Downloading {total} tracks into '{dest_dir}'")

    for i in range(total):
        try:
            track = tracks[i]
            track_name = fix_mojibake((track.get('name') or '').strip())
            sanitized_track_name = sanitize_filename(track_name).lower()

            # If skip_existing enabled, check dest_dir for files containing track name
            if skip_existing:
                existing_files = [f.name.lower() for f in dest_dir.iterdir() if f.is_file()]
                found = False
                for fname in existing_files:
                    if sanitized_track_name and sanitized_track_name in fname:
                        found = True
                        break
                    if track_name and track_name.lower() in fname:
                        found = True
                        break
                if found:
                    print(f"[{i+1}/{total}] Skipping existing: {track_name}")
                    continue

            print(f"[{i+1}/{total}] Downloading track index {i}... {track_name}")
            download_track(playlist, i, base_url, download_track_endpoint, out_dir=str(dest_dir), max_retries=max_retries, backoff_base=backoff_base)
        except Exception as e:
            print(f"Error downloading track {i}: {e}")
        # small delay to avoid hammering server
        time.sleep(0.4)



def main():
    p = argparse.ArgumentParser(description='Spotisaver CLI helper (non-UI tasks from index.js)')
    p.add_argument('--playlist-json', help='Path to a playlist JSON file (structure like the JS playlistData)')
    p.add_argument('--playlist-url', help='URL returning playlist JSON')
    p.add_argument('--export-txt', help='Export playlist tracks to TXT file')
    p.add_argument('--download-track', type=int, help='Download single track by zero-based index')
    p.add_argument('--download-all', action='store_true', help='Request playlist download on server')
    p.add_argument('--download-all-tracks', action='store_true', help='Download all tracks from playlist to local folder (named by playlist id)')
    p.add_argument('--skip-existing', action='store_true', help='When downloading all tracks, skip files that already exist in destination folder')
    p.add_argument('--max-retries', type=int, default=3, help='Max retries for HTTP POST on 429 responses')
    p.add_argument('--backoff-base', type=float, default=1.0, help='Base seconds for backoff when retrying after 429')
    p.add_argument('--base-url', help='Base URL of server (e.g. https://example.com)')
    p.add_argument('--download-track-endpoint', default='/api/download_track.php')
    p.add_argument('--download-playlist-endpoint', default='/api/download_playlist.php')
    p.add_argument('--create-zip-endpoint', default='/api/create_zip.php')
    p.add_argument('--heartbeat-endpoint', default='/api/heartbeat.php')
    p.add_argument('--out-dir', default='downloads')
    args = p.parse_args()

    playlist = None
    if args.playlist_json:
        playlist = load_playlist_from_file(args.playlist_json)
    elif args.playlist_url:
        playlist = load_playlist_from_url(args.playlist_url, base_url=args.base_url)
    else:
        print('No playlist source provided (use --playlist-json or --playlist-url)')
        return

    if args.export_txt:
        export_txt(playlist, args.export_txt)

    if args.download_track is not None:
        try:
            download_track(playlist, args.download_track, args.base_url, args.download_track_endpoint, out_dir=args.out_dir)
        except Exception as e:
            print('Error downloading track:', e)

    if args.download_all:
        try:
            request_playlist_download(
                playlist,
                args.base_url,
                args.download_playlist_endpoint,
                args.create_zip_endpoint if args.create_zip_endpoint else None,
                args.heartbeat_endpoint,
            )
        except Exception as e:
            print('Error requesting playlist download:', e)

    if args.download_all_tracks:
        try:
            download_all_tracks(playlist, args.base_url, args.download_track_endpoint, out_root=args.out_dir, skip_existing=args.skip_existing, max_retries=args.max_retries, backoff_base=args.backoff_base)
        except Exception as e:
            print('Error downloading tracks:', e)


if __name__ == '__main__':
    main()
