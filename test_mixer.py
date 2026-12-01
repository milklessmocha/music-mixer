"""Self-check: python test_mixer.py"""
import asyncio
import json
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot
import meta
import mixer
import suggest
import users
from bot import default_fade, formats_keyboard, parse_name, parse_period, probe_duration

meta.SOURCES = {}  # no network in tests; the song info cases below install fakes

# users: the owner is always admin; others are stored with a role; ALLOWED_USERS is imported once into an empty store
with tempfile.TemporaryDirectory() as d:
    os.environ["ALLOWED_USERS"] = "5, 6,junk,1"
    users.init(f"{d}/users.db", 1)
    assert users.role(1) == "admin" and users.role(5) == users.role(6) == "user" and users.role(2) is None
    assert users.add(2, "admin", "Ann", 1) is None and users.role(2) == "admin"
    assert users.add(2, "user", None, 1) == "admin" and users.role(2) == "user"
    assert [r["name"] for r in users.all_users() if r["id"] == 2] == ["Ann"]  # a role change keeps the name
    for bad in (lambda: users.add(1, "user", None, 2), lambda: users.remove(1), lambda: users.add(3, "guest", None, 1)):
        try:
            bad()
            raise AssertionError("accepted")
        except ValueError:
            pass
    assert users.remove(5) and not users.remove(5) and users.role(5) is None
    os.environ["ALLOWED_USERS"] = "8"
    users.init(f"{d}/users.db", 1)  # reopened: everything kept, nothing imported into a store that has users
    assert users.role(2) == "user" and users.role(6) == "user" and users.role(8) is None
    del os.environ["ALLOWED_USERS"]
users.init(":memory:", 7)  # the bot tests below talk as user 7, the owner


def rejects(text, duration=200):
    try:
        parse_period(text, duration)
    except ValueError:
        return True
    return False


def click_track(path, bpm, seconds=30):
    audio = np.zeros(seconds * mixer.SR, np.float32)
    click = np.sin(np.arange(2000) * 2 * np.pi * 60 / mixer.SR) * np.exp(-np.arange(2000) / 400)
    for t in np.arange(0, seconds, 60 / bpm):
        i = int(t * mixer.SR)
        audio[i:i + 2000] += click[:len(audio) - i]
    audio += np.random.default_rng(0).normal(0, 0.01, audio.size).astype(np.float32)  # some highs
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(mixer.SR), "-ac", "1", "-i", "-", str(path)],
                   input=audio.tobytes(), check=True)


# period parsing
assert parse_period("1:2 - 3:00", 200) == (62, 180, None)
assert parse_period("start - end", 200) == (0, 200, None)
assert parse_period("00:00 - 1:00", 200) == parse_period("start - 1:00", 200) == (0, 60, None)
assert parse_period("start-end-0:10", 200) == (0, 200, 10)
assert parse_period("START - END", 200) == (0, 200, None)
for bad in ["2:00 - 1:00", "0:10 - 3:21", "0:61 - 1:00", "start - end - 0:02", "0:10 - 0:30 - 0:11",
            "0:10 - 0:15", "end - start", "hello", "1:00", "0:10 - 0:30 - 0:05 - 0:01", "90 - 120"]:
    assert rejects(bad), bad
assert not rejects("0:10 - 0:30 - 0:10")

# mix name
assert parse_name("  Friday set vol. 2 ") == "Friday set vol. 2"
assert parse_name("mix v1.10") == "mix v1.10"
for bad in ["", " ", "x" * 65, "set.mp3", "set.flac", "a/b", "a\\b", "what?", ".hidden"]:
    try:
        parse_name(bad)
        raise AssertionError(bad)
    except ValueError:
        pass

# format checklist: one button per format, then All, then Submit
rows = formats_keyboard({"mp3"}).inline_keyboard
labels = [b.text for row in rows for b in row]
assert labels[0] == "✅ mp3" and labels.count("⬜ All extensions") == 1 and labels[-1] == "Submit"
assert all(b.callback_data.startswith("fmt:") for row in rows for b in row)
assert "✅ All extensions" in [b.text for row in formats_keyboard(set(mixer.FORMATS)).inline_keyboard for b in row]
assert "⬜ wav" not in [b.text for row in formats_keyboard(set(), ["mp3", "ogg"]).inline_keyboard for b in row]

# default fade
assert default_fade(120, 200) == 6
assert default_fade(40, 200) == 3
assert default_fade(50, 200) == 3
assert default_fade(130, 200) == 7
assert default_fade(200) == 10

# tempo
assert mixer.match_octave(124, 120) == 124
assert mixer.match_octave(62, 120) == 124   # half-time reading
assert mixer.match_octave(250, 120) == 125  # double-time reading

# ramp: 120 -> 128 BPM over the overlap, every click lands where the ramp math puts it
SR = mixer.SR
a = np.random.default_rng(0).normal(0, 0.01, (SR * 8, 2)).astype(np.float32)
for k in range(16):
    a[int(k * 0.5 * SR):int(k * 0.5 * SR) + 200] = 1
T = 2 * 120 * 8 / (120 + 128)
y = mixer.ramp(a, 120, 128, 120, T)
assert len(y) == int(T * SR)
hot = np.abs(y[:, 0]) > 0.5
clicks = np.flatnonzero(hot[1:] & ~hot[:-1]) / SR
clicks = clicks[np.r_[True, np.diff(clicks) > 0.2]]
acc = 8 / (2 * T)  # input beat k*0.5 s is reached at the root of 120 t + acc t^2 = 60 k
predicted = (-120 + np.sqrt(120 ** 2 + 4 * acc * 60 * np.arange(16))) / (2 * acc)
assert max(np.abs(predicted - t).min() for t in clicks) < 0.008
assert np.diff(clicks)[0] > 0.49 and np.diff(clicks)[-1] < 0.48  # spacing shrinks from 0.500 toward 0.469
assert np.abs(mixer.ramp(a, 120, 120, 120, 8.0) - a).max() < 1e-6  # steady tempo is an exact copy

# crossfade starts as pure outgoing and ends as pure incoming
rng = np.random.default_rng(1)
a, b = rng.normal(size=(44100, 2)).astype(np.float32), rng.normal(size=(44100, 2)).astype(np.float32)
x = mixer.crossfade(a, b, 0.5)
assert np.allclose(x[0], a[0], atol=1e-4) and np.allclose(x[-1], b[-1], atol=1e-4)

# end to end
with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    click_track(d / "a.wav", 120)
    click_track(d / "b.wav", 128)
    assert abs(probe_duration(d / "a.wav") - 30) < 0.1
    for name, bpm in [("a.wav", 120), ("b.wav", 128)]:
        found, beats = mixer.analyze(d / name, 0, 30)
        assert abs(found - bpm) < 0.5, (name, found)
        assert np.abs(beats - np.round(beats * bpm / 60) * 60 / bpm).max() < 0.03, name  # grid sits on the clicks
    fade = 8
    mix = mixer.render([(d / "a.wav", 0, 30, fade), (d / "b.wav", 0, 30, 5)], progress=lambda s: None)
    seconds = len(mix) / SR
    for ext in mixer.FORMATS:
        mixer.encode(mix, d / f"mix.{ext}")
        assert abs(probe_duration(d / f"mix.{ext}") - seconds) < 0.2, ext
    # a plays 22 s, then the 8 s overlap ramps 120 -> 128 BPM and takes T, then b's remaining 30 - 7.5 s
    expected = 22 + T + 30 - 8 * 120 / 128
    assert abs(seconds - expected) < 0.3, (seconds, expected)
    assert abs(mixer.analyze(d / "mix.mp3", 2, 20)[0] - 120) < 0.5   # before the overlap: a's tempo
    assert abs(mixer.analyze(d / "mix.mp3", 32, 50)[0] - 128) < 0.5  # after it: b's tempo


# finish(): a format over the upload limit keeps the session and brings the picker back without it
class FakeChat:
    def __init__(self):
        self.chat, self.texts, self.markups, self.files = type("C", (), {"id": 1}), [], [], []

    async def answer(self, text, reply_markup=None, **_):
        self.texts.append(text)
        self.markups.append(reply_markup)
        return self

    async def edit_text(self, text, **_):
        self.texts.append(text)

    async def send_audio(self, chat_id, file, **_):
        self.files.append(file.filename)

    send_document = send_audio


async def finish_twice():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        click_track(d / "a.wav", 120)
        click_track(d / "b.wav", 128)
        session = d / "session"
        session.mkdir()
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        tracks = [{"path": str(d / "a.wav"), "begin": 0, "end": 30, "fade": 8},
                  {"path": str(d / "b.wav"), "begin": 0, "end": 30, "fade": None}]
        await state.set_data({"dir": str(session), "tracks": tracks, "name": "set", "formats": ["mp3", "wav"]})
        chat = FakeChat()
        bot.TG_UPLOAD_LIMIT = 3 * 1024 * 1024  # ~52 s mix: mp3 ~1.2 MB fits, wav ~9 MB doesn't
        await bot.finish(chat, state, chat)
        assert chat.files == ["set.mp3"], chat.files
        assert await state.get_state() == bot.MixFlow.choosing_formats
        assert (await state.get_data())["blocked"] == ["wav"] and session.exists()
        picker = [b.text for row in chat.markups[-1].inline_keyboard for b in row]
        assert "⬜ wav" not in picker and "⬜ mp3" in picker

        await state.update_data(formats=["ogg"])
        await bot.finish(chat, state, chat)
        assert chat.files == ["set.mp3", "set.ogg"] and chat.texts[-1] == "Done!"
        assert await state.get_state() is None and not session.exists()


asyncio.run(finish_twice())


# idle sessions expire; any action restarts the clock
async def idle_timeout():
    with tempfile.TemporaryDirectory() as d:
        session = Path(d) / "session"
        session.mkdir()
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        chat = FakeChat()
        chat.send_message = lambda chat_id, text, **kw: chat.answer(text, **kw)
        data = {"event_chat": chat.chat, "event_from_user": chat.chat, "state": state, "bot": chat}

        async def start_mix(event, data):
            await state.set_state(bot.MixFlow.waiting_audio)
            await state.set_data({"dir": str(session)})

        bot.SESSION_TIMEOUT = 0.3
        await bot.session_timer(start_mix, None, data)
        await asyncio.sleep(0.2)
        await bot.session_timer(lambda e, d: asyncio.sleep(0), None, data)  # activity at 0.2 s restarts the clock
        await asyncio.sleep(0.2)
        assert await state.get_state() is not None and session.exists()  # 0.4 s total, but only 0.2 s idle
        await asyncio.sleep(0.2)
        assert await state.get_state() is None and not session.exists()
        assert "expired" in chat.texts[-1]
        assert chat.markups[-1] is bot.DECK  # the command buttons come back with the expiry notice


asyncio.run(idle_timeout())


# /download: the link becomes the whole track, the same as /mix + "start - end" + /done
async def download_flow():
    with tempfile.TemporaryDirectory() as d:
        click_track(Path(d) / "a.wav", 120)
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_data({"dir": d, "tracks": [], "pending": None, "single": True})
        chat = FakeChat()
        await bot.accept_audio(chat, state, Path(d) / "a.wav")
        track = (await state.get_data())["tracks"][0]
        assert (track["begin"], track["fade"]) == (0, None) and abs(track["end"] - 30) < 0.1
        assert track["end"] == parse_period("start - end", track["duration"])[1]
        assert await state.get_state() == bot.MixFlow.waiting_name


asyncio.run(download_flow())

# song info: what a link says, strict matching, merging, and where it ends up
h = meta.hint_from_info({"title": "Daft Punk - Around The World (Official Music Video Remastered)", "uploader": "Daft Punk"})
assert (h["artist"], h["title"]) == ("Daft Punk", "Around The World"), h
h2 = meta.hint_from_info({"title": "Around the World", "uploader": "Daft Punk - Topic"})
assert (h2["artist"], h2["title"]) == ("Daft Punk", "Around the World"), h2
h3 = meta.hint_from_info({"title": "Daft Punk - Get Lucky (Official Audio) ft. Pharrell Williams", "uploader": "x"})
assert (h3["artist"], h3["title"]) == ("Daft Punk", "Get Lucky") and "pharrell" in h3["haystack"], h3
tg = meta.hint_from_telegram(type("Doc", (), {"file_name": "01. Daft Punk - Around the World.mp3"})())
assert (tg["artist"], tg["title"]) == ("Daft Punk", "Around the World"), tg
assert meta.hint_from_telegram(type("Voice", (), {})()) is None

song_ok = {"title": "Around the World", "artists": ["Daft Punk"], "duration": 243}
assert meta.matches(song_ok, h, 242) and meta.matches(song_ok, h2, 242)
assert meta.matches({**song_ok, "title": "Around the World (Radio Edit)"}, h, 242)  # a cut of the same recording
assert not meta.matches({**song_ok, "artists": ["Christian Prommer's Drumlesson"]}, h, 242)  # tribute album
assert not meta.matches({**song_ok, "duration": 430}, h, 242)  # album version vs video edit
assert not meta.matches({**song_ok, "title": "Around the World (Get Groovy Mix)"}, h, 242)  # a remix
assert not meta.matches({**song_ok, "duration": None}, h, 242)
assert meta.norm("Beyoncé & JAY-Z") == "beyonce jay z" and meta.norm("Мумий Тролль!") == meta.norm("МУМИЙ  тролль")
assert meta.norm("Мумий Тролль")  # non-Latin scripts are kept, not dropped

found = {"MusicBrainz": {"title": "Around the World", "artist": "Daft Punk", "album": "Homework", "year": "1996",
                         "genres": ["electronic", "house", "french house", "techno"]},
         "Deezer": {"title": "Around The World (Radio Edit)", "artist": "Daft Punk", "album": "Singles", "year": "2010",
                    "genres": ["Dance"], "cover": "https://cover"}}
merged = meta.merge(found, h)
assert merged == {"title": "Around the World", "artist": "Daft Punk", "album": "Homework", "year": "1996",
                  "genre": "electronic / house / french house", "cover_url": "https://cover",
                  "sources": ["MusicBrainz", "Deezer"]}, merged
assert meta.merge({}, h)["title"] == "Around The World" and meta.merge({}, h)["sources"] == []
assert meta.merge({}, None)["sources"] == [] and meta.display(meta.merge({}, None)) is None


async def fake_deezer(session, hint, duration):
    return {"title": "Around the World", "artist": "Daft Punk", "year": 1997, "genres": ["Dance"]}


async def broken(session, hint, duration):
    raise RuntimeError("down")


async def lookups():
    meta.SOURCES = {"MusicBrainz": broken, "Deezer": fake_deezer}  # a failing source adds nothing, fails nothing
    try:
        info = await meta.lookup(h, 242, "/nonexistent/cover.jpg")
    finally:
        meta.SOURCES = {}
    assert (info["year"], info["genre"], info["sources"], info["cover"]) == ("1997", "Dance", ["Deezer"], None), info
    return info


info = asyncio.run(lookups())
assert bot.song_line(info, 242).startswith("Daft Punk - Around the World (1997, Dance), length 04:02.\nInfo from Deezer")
assert bot.file_name_from(info) == "Daft Punk - Around the World"
assert bot.file_name_from({"artist": "AC/DC", "title": "T.N.T.", "album": None}) == "AC DC - T.N.T."
assert bot.file_name_from({"artist": None, "title": None}) is None

# tags: one track carries its song's info and cover; a mix gets its name, the artists and a tracklist
one, cover = bot.file_tags([{"meta": {**info, "cover": "c.jpg"}}], "my file")
assert one == {"title": "Around the World", "artist": "Daft Punk", "date": "1997", "genre": "Dance"} and cover == "c.jpg"
mix_tags, cover = bot.file_tags([{"meta": info}, {"meta": {"artist": "Justice", "title": "D.A.N.C.E."}}, {}], "set")
assert mix_tags == {"title": "set", "artist": "Daft Punk, Justice", "comment":
                    "1. Daft Punk - Around the World (1997)\n2. Justice - D.A.N.C.E.\n3. unknown song"} and cover is None
with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=600x400", "-frames:v", "1",
                    str(d / "big.png")], check=True)
    meta.jpeg(d / "big.png", d / "cover.jpg", 320)  # what Telegram gets as the player thumbnail
    size = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                           str(d / "cover.jpg")], capture_output=True, text=True).stdout.strip()
    assert size == "320,213", size
    tone = np.zeros((mixer.SR * 2, 2), np.float32)
    for ext in mixer.FORMATS:
        mixer.encode(tone, d / f"t.{ext}", {"title": "Around the World", "artist": "Daft Punk", "genre": "Dance"},
                     d / "cover.jpg")
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream=codec_type",
                                "-of", "json", str(d / f"t.{ext}")], capture_output=True, text=True).stdout
        tags = {k.lower(): v for k, v in json.loads(probe)["format"].get("tags", {}).items()}
        streams = [s["codec_type"] for s in json.loads(probe)["streams"]]
        if ext != "ogg":  # opus keeps its tags on the stream, checked below
            assert tags.get("title") == "Around the World" and tags.get("artist") == "Daft Punk", (ext, tags)
        assert ("video" in streams) == (ext in mixer.COVER_FORMATS), (ext, streams)
    opus = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream_tags=title", "-of", "csv=p=0",
                           str(d / "t.ogg")], capture_output=True, text=True).stdout.strip()
    assert opus == "Around the World", opus


# /download offers 'Artist - Title' as the file name; tapping it moves on to the formats
async def download_name_button():
    with tempfile.TemporaryDirectory() as d:
        click_track(Path(d) / "a.wav", 120)
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_data({"dir": d, "tracks": [], "pending": None, "single": True})
        chat = FakeChat()
        chat.edit_reply_markup = lambda **_: asyncio.sleep(0)

        async def fake(session, hint, duration):
            return {"title": "Song", "artist": "Band", "genres": []}

        meta.SOURCES = {"Deezer": fake}
        try:
            await bot.accept_audio(chat, state, Path(d) / "a.wav", meta.hint("Band - Song (Official Video)"))
        finally:
            meta.SOURCES = {}
        assert chat.markups[-1].inline_keyboard[0][0].text == "Use: Band - Song", chat.markups[-1]
        await bot.got_name_button(FakeCallback("name:use", chat), state)
        data = await state.get_data()
        assert data["name"] == "Band - Song" and data["tracks"][0]["meta"]["artist"] == "Band"
        assert await state.get_state() == bot.MixFlow.choosing_formats
# /suggest: keys, ranking on songs with a known structure, valid copy-paste output, bot flow
def tones(*freqs):
    chroma = np.zeros(12)
    for f in freqs:
        chroma[int(round(12 * np.log2(f / 440) + 9)) % 12] += 1
    return chroma


C_MAJOR, A_MINOR, FS_MAJOR = (261.6, 329.6, 392.0), (220.0, 261.6, 329.6), (370.0, 466.2, 554.4)
assert [suggest.camelot(tones(*c)) for c in (C_MAJOR, A_MINOR, FS_MAJOR)] == ["8B", "8A", "2B"]
assert suggest.key_match("8B", "8A") == suggest.key_match("8A", "9A") == 1.0
assert suggest.key_match("8A", "10A") == 0.5 and suggest.key_match("8B", "2B") == 0.0
assert suggest.key_match("12B", "1B") == 1.0  # the wheel wraps


def song(path, bpm, sections, chord):
    """sections: (bars, loud). Loud: kick on every beat (accent on 1), bass and chord. Quiet: soft chord only."""
    beat = 60 / bpm
    t = np.arange(int(sum(n for n, _ in sections) * 4 * beat * SR)) / SR
    y, bar = np.zeros_like(t), 0
    for n_bars, loud in sections:
        lo, hi = int(bar * 4 * beat * SR), int((bar + n_bars) * 4 * beat * SR)
        y[lo:hi] += (0.3 if loud else 0.08) * sum(np.sin(2 * np.pi * f * t[lo:hi]) for f in chord) / len(chord)
        if loud:
            y[lo:hi] += 0.2 * np.sin(2 * np.pi * chord[0] / 4 * t[lo:hi])
            for k in range(n_bars * 4):
                i = lo + int(k * beat * SR)
                n = min(4000, len(y) - i)
                y[i:i + n] += (1.0 if k % 4 == 0 else 0.6) * np.sin(2 * np.pi * 55 * np.arange(n) / SR) * np.exp(-np.arange(n) / 800)
        bar += n_bars
    y += np.random.default_rng(0).normal(0, 0.003, y.size)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-", str(path)],
                   input=y.astype(np.float32).tobytes(), check=True)
    return len(t) / SR


class FakeCallback:
    def __init__(self, data, message):
        self.data, self.message = data, message

    async def answer(self, *_, **__):
        pass


async def suggest_flow():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        dur_a = song(d / "a.wav", 124, [(48, True), (16, False)], C_MAJOR)  # loud, then a 16-bar outro
        dur_b = song(d / "b.wav", 126, [(16, False), (48, True)], A_MINOR)  # 16-bar intro, then loud
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_state(bot.MixFlow.waiting_audio)
        await state.set_data({"dir": str(d), "tracks": [], "pending": None, "suggest": True})
        chat = FakeChat()
        chat.delete = lambda: asyncio.sleep(0)
        chat.edit_reply_markup = lambda **_: asyncio.sleep(0)
        await bot.accept_audio(chat, state, d / "a.wav")
        assert await state.get_state() == bot.MixFlow.waiting_audio and "second" in chat.texts[-1]
        await bot.accept_audio(chat, state, d / "b.wav")
        assert await state.get_state() == bot.MixFlow.choosing_suggestion

        found = (await state.get_data())["suggestions"]
        assert 1 <= len(found) <= suggest.TOP
        assert [s["score"] for s in found] == sorted((s["score"] for s in found), reverse=True)
        best = found[0]
        outro = 48 * 4 * 60 / 124
        assert best["end"] - best["fade"] > outro - 1 and best["begin"] == 0, best  # leave in the outro, enter at the top
        for s in found:  # what's shown is valid /mix input
            parse_period(s["a"], dur_a)
            parse_period(s["b"], dur_b)
        assert len(chat.markups[-1].inline_keyboard[0]) == len(found)

        await bot.got_suggestion(FakeCallback("sug:0", chat), state)
        a, b = (await state.get_data())["tracks"]
        assert (a["begin"], a["end"], a["fade"]) == (0, best["end"], best["fade"])
        assert (b["begin"], b["end"], b["fade"]) == (best["begin"], b["duration"], None)
        assert await state.get_state() == bot.MixFlow.waiting_name


asyncio.run(suggest_flow())
asyncio.run(download_name_button())
# /analyze: report per track and the best order; a quiet outro into a matching quiet intro goes first
async def analyze_flow():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        song(d / "c.wav", 100, [(8, True), (24, True)], FS_MAJOR)  # clashes in key and tempo with both
        song(d / "a.wav", 124, [(24, True), (8, False)], C_MAJOR)  # quiet outro
        song(d / "b.wav", 126, [(8, False), (24, True)], A_MINOR)  # quiet intro, relative key of a
        names = ["c", "a", "b"]
        profiles = [suggest.profile(d / f"{n}.wav", probe_duration(d / f"{n}.wav")) for n in names]
        order = suggest.best_order(profiles)
        assert "1 2" in " ".join(map(str, order)), order  # a (index 1) right before b (index 2)
        assert suggest.pair(profiles[1], profiles[2]) > suggest.pair(profiles[2], profiles[1])

        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_state(bot.MixFlow.waiting_audio)
        await state.set_data({"dir": str(d), "tracks": [], "pending": None, "analyze": True})
        chat = FakeChat()
        chat.delete = lambda: asyncio.sleep(0)
        for n in names:
            await bot.accept_audio(chat, state, d / f"{n}.wav", meta.hint(f"song {n}"))
        assert "/done" in chat.texts[-1] and len((await state.get_data())["tracks"]) == 3
        await bot.cmd_done(chat, state)
        report = chat.texts[-1]
        assert "song a" in report and "8B" in report and "Best order:" in report, report
        assert "2 -> 3" in report  # a -> b, numbered as sent
        assert await state.get_state() is None and not d.exists()  # session and its downloads are gone


asyncio.run(analyze_flow())
# deck: buttons show readable labels, and pressing one (which sends the label) runs the command
assert bot.label("/done") == "Done" and bot.label("/three-word-command") == "Three word command"
assert [[b.text for b in row] for row in bot.DECK.keyboard] == [["Mix", "Download", "Suggest", "Analyze"],
                                                                 ["Done", "Cancel"]]


async def deck_press():
    from aiogram import Bot
    from aiogram.client.session.base import BaseSession
    from aiogram.types import Chat, Message, Update, User

    class OfflineSession(BaseSession):  # answers every API call locally, nothing reaches Telegram
        async def make_request(self, bot, method, timeout=None):
            return Message(message_id=1, date=0, chat=Chat(id=1, type="private"), text="x")

        async def stream_content(self, *a, **k):
            yield b""

        async def close(self):
            pass

    tg = Bot("1:x", session=OfflineSession())
    me = User(id=7, is_bot=False, first_name="me")
    state = bot.dp.fsm.get_context(tg, chat_id=7, user_id=7)
    for text, expected in [("Mix", bot.MixFlow.waiting_audio), ("Cancel", None), ("/mix", bot.MixFlow.waiting_audio)]:
        msg = Message(message_id=1, date=0, chat=Chat(id=7, type="private"), from_user=me, text=text)
        await bot.dp.feed_update(tg, Update(update_id=1, message=msg))
        assert await state.get_state() == expected, (text, await state.get_state())
    await bot.drop_session(state)
    for task in bot.timers.values():
        task.cancel()


asyncio.run(deck_press())
# links: yt-dlp gets a copy of the cookies file when there is one, and nothing when there isn't
class FakeYDL:
    seen = []
    info = {"title": "t", "duration": 60}

    def __init__(self, opts):
        FakeYDL.seen.append(opts)
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def extract_info(self, url, download):
        return dict(FakeYDL.info)

    def process_ie_result(self, info, download):
        Path(self.opts["outtmpl"].replace("%(ext)s", "m4a")).write_bytes(b"x")


with tempfile.TemporaryDirectory() as d:
    d, real = Path(d), bot.yt_dlp.YoutubeDL
    bot.yt_dlp.YoutubeDL, bot.COOKIES = FakeYDL, d / "youtube.txt"
    try:
        assert bot.fetch_url("https://x", d, 0)[1]["title"] == "t" and "cookiefile" not in FakeYDL.seen[-1]
        bot.COOKIES.write_text("# Netscape HTTP Cookie File\n")
        bot.fetch_url("https://x", d, 1)
        copy = Path(FakeYDL.seen[-1]["cookiefile"])
        assert copy != bot.COOKIES and copy.read_text() == bot.COOKIES.read_text()
        assert "extractor_args" not in FakeYDL.seen[-1]  # no helper configured, as in a local run
        bot.POT_PROVIDER = "http://pot-provider:4416"
        bot.fetch_url("https://x", d, 2)
        assert FakeYDL.seen[-1]["extractor_args"] == {"youtubepot-bgutilhttp": {"base_url": ["http://pot-provider:4416"]}}
        # a SoundCloud 30 s preview is refused before anything is downloaded
        FakeYDL.info = {"title": "t", "duration": 30.0, "format_id": "http_mp3_1_0_preview"}
        try:
            bot.fetch_url("https://x", d, 3)
            raise AssertionError("preview accepted")
        except ValueError as e:
            assert "preview" in str(e) and not list(d.glob("3-url.*"))
    finally:
        bot.yt_dlp.YoutubeDL = real


# user management through the real dispatcher: strangers are ignored, admins add/remove, plain users can't
async def user_admin():
    from aiogram import Bot
    from aiogram.client.session.base import BaseSession
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
    from aiogram.methods import DeleteMyCommands, GetChat, SendMessage, SetMyCommands
    from aiogram.types import Chat, Message, SharedUser, Update, User, UsersShared

    sent = []

    class OfflineSession(BaseSession):  # records every API call; nothing reaches Telegram
        async def make_request(self, bot, method, timeout=None):
            sent.append(method)
            if isinstance(method, GetChat):
                raise TelegramBadRequest(method, "chat not found")
            if isinstance(method, SendMessage) and method.chat_id == 42 and "access" in method.text:  # never opened it
                raise TelegramForbiddenError(method, "bot can't initiate conversation with a user")
            return Message(message_id=1, date=0, chat=Chat(id=1, type="private"), text="x")

        async def stream_content(self, *a, **k):
            yield b""

        async def close(self):
            pass

    tg = Bot("1:x", session=OfflineSession())

    async def say(user_id, text=None, **extra):
        """Send a message as user_id; returns the bot's replies to that chat."""
        msg = Message(message_id=1, date=0, chat=Chat(id=user_id, type="private"), text=text,
                      from_user=User(id=user_id, is_bot=False, first_name="u"), **extra)
        start = len(sent)
        await bot.dp.feed_update(tg, Update(update_id=1, message=msg))
        return [m for m in sent[start:] if isinstance(m, SendMessage) and m.chat_id == user_id]

    state42 = bot.dp.fsm.get_context(tg, chat_id=42, user_id=42)
    assert await say(42, "/mix") == [] and await state42.get_state() is None  # a stranger gets nothing
    def last_menu(chat_id):
        """The latest "/" menu change for one chat: the commands set, or 'default' after a delete."""
        for m in reversed(sent):
            if isinstance(m, (SetMyCommands, DeleteMyCommands)) and getattr(m.scope, "chat_id", None) == chat_id:
                return [c.command for c in m.commands] if isinstance(m, SetMyCommands) else "default"

    await bot.setup_menus(tg)  # at start: the default list for everyone, the admin list in the owner's chat
    default = next(m for m in sent if isinstance(m, SetMyCommands) and m.scope is None)
    assert "adduser" not in [c.command for c in default.commands] and "mix" in [c.command for c in default.commands]
    assert last_menu(7)[-3:] == ["adduser", "removeuser", "users"] and "mix" in last_menu(7)

    reply = await say(7, "/adduser 42")
    assert last_menu(42) == "default"
    assert users.role(42) == "user" and "Added 42 as user" in reply[0].text and "haven't opened" in reply[0].text
    await say(42, "/mix")
    assert await state42.get_state() == bot.MixFlow.waiting_audio
    assert [m.text for m in await say(42, "/adduser 43")] == ["Only admins can manage users."]
    assert users.role(43) is None
    assert (await say(7, "/adduser 42 admin"))[0].text == "42 was user, now admin."
    assert "adduser" in last_menu(42)  # a new admin's menu shows the admin commands right away
    assert (await say(7, "/adduser 42 boss"))[0].text.startswith("Use /adduser")
    assert (await say(7, "/adduser 7"))[0].text == "That's the owner, who is always an admin."

    picker = (await say(7, "/adduser"))[0].reply_markup
    assert picker.keyboard[0][0].request_users is not None
    shared = UsersShared(request_id=1, users=[SharedUser(user_id=50, first_name="Bo"), SharedUser(user_id=51)])
    reply = await say(7, users_shared=shared)
    assert users.role(50) == users.role(51) == "user" and reply[0].reply_markup is bot.DECK
    assert "Added Bo (50) as user. They got a message" in reply[0].text and "Added 51 as user" in reply[0].text
    assert any(isinstance(m, SendMessage) and m.chat_id == 50 and "access" in m.text for m in sent)  # Bo was told

    listing = (await say(7, "/users"))[0].text
    assert listing.startswith("7: admin, owner") and "Bo (50): user, added by owner" in listing, listing
    assert "Admin:" in (await say(7, "/help"))[0].text and "Admin:" not in (await say(50, "/help"))[0].text

    assert (await say(7, "/removeuser 42"))[0].text.startswith("Removed 42")
    assert last_menu(42) == "default"  # and loses them when removed
    assert users.role(42) is None and await state42.get_state() is None  # their /mix session is gone
    assert await say(42, "/mix") == []
    assert (await say(7, "/removeuser 7"))[0].text == "The owner can't be removed."
    assert (await say(7, "/removeuser 42"))[0].text == "42 isn't a user."
    for task in bot.timers.values():
        task.cancel()


asyncio.run(user_admin())
print("ok")
