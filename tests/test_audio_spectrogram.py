from src.audio_spectrogram import build_spectrogram_filter, get_channel_names, get_spectrogram_sources, prompt_audio_stream_positions, select_audio_streams


def test_prompt_audio_stream_positions_uses_cli_ui_and_defaults_to_all(monkeypatch):
    recorded = {}

    def ask_string(*question, default=None):
        recorded["question"] = question
        recorded["default"] = default
        return

    monkeypatch.setattr("src.audio_spectrogram.cli_ui.ask_string", ask_string)

    assert prompt_audio_stream_positions() == "all"  # noqa: S101
    assert recorded == {"question": ("Select audio stream positions (e.g. 0,1 or all)",), "default": "all"}  # noqa: S101


def test_select_audio_streams_accepts_positions_and_removes_duplicates():
    streams = [{"index": 2}, {"index": 5}, {"index": 9}]

    assert select_audio_streams(streams, "2,0,2") == [streams[2], streams[0]]  # noqa: S101


def test_select_audio_streams_only_accepts_all_for_every_stream():
    streams = [{"index": 2}, {"index": 5}, {"index": 9}]

    assert select_audio_streams(streams, "3") == []  # noqa: S101
    assert select_audio_streams(streams, "all") == streams  # noqa: S101


def test_get_spectrogram_sources_uses_every_music_track_and_applies_limit(tmp_path):
    tracks = [tmp_path / f"track-{number}.flac" for number in range(3)]
    for track in tracks:
        track.touch()

    assert get_spectrogram_sources("MUSIC", [str(track) for track in tracks], None, 2) == tracks[:2]  # noqa: S101


def test_get_spectrogram_sources_only_uses_audio_files_for_audiobooks(tmp_path):
    chapter = tmp_path / "chapter-01.m4b"
    cover = tmp_path / "cover.jpg"
    chapter.touch()
    cover.touch()

    assert get_spectrogram_sources("BOOK", [str(cover), str(chapter)], None, 12) == [chapter]  # noqa: S101


def test_spectrogram_filter_keeps_stereo_channels_separate_without_resampling():
    graph = build_spectrogram_filter(3, 2)

    assert graph.startswith("[0:3]showspectrumpic=")  # noqa: S101
    assert "mode=separate" in graph  # noqa: S101
    assert "aresample" not in graph  # noqa: S101


def test_spectrogram_filter_keeps_surround_channels_separate_in_a_taller_plot():
    graph = build_spectrogram_filter(1, 6)

    assert graph.startswith("[0:1]showspectrumpic=s=1920x1440:mode=separate")  # noqa: S101
    assert "s=1920x1080:" in build_spectrogram_filter(1, 2)  # noqa: S101


def test_get_channel_names_follows_the_layout_and_falls_back_to_numbers():
    assert get_channel_names(6, "5.1(side)") == ["FL", "FR", "FC", "LFE", "SL", "SR"]  # noqa: S101
    assert get_channel_names(3, "") == ["CH 1", "CH 2", "CH 3"]  # noqa: S101
    assert get_channel_names(8, "5.1") == [f"CH {number}" for number in range(1, 9)]  # noqa: S101
    assert get_channel_names(1, "mono") == []  # noqa: S101


def test_add_header_labels_panels_from_bottom_to_top(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw

    from src import audio_spectrogram

    drawn: dict[str, tuple[int, int]] = {}
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda _self, xy, text, **_kwargs: drawn.update({text: xy}))
    image_path = tmp_path / "spectrum.png"
    Image.new("RGB", (2204, 1568)).save(image_path)

    names = ["FL", "FR", "FC", "LFE", "SL", "SR"]
    audio_spectrogram._add_header(image_path, "Title", "Subtitle", names)

    # 100 px header + 64 px legend margin + 8 px padding, then one 240 px panel per channel.
    assert [drawn[name] for name in reversed(names)] == [(152, 172 + 240 * panel) for panel in range(6)]  # noqa: S101


def test_generate_spectrogram_uses_uncompressed_intermediate_png(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from src import audio_spectrogram

    recorded_cmd: list[str] = []
    header_calls: list[tuple[str, str]] = []

    def fake_run(command, **_kwargs):
        recorded_cmd.extend(command)
        output_path = tmp_path / command[-1] if not audio_spectrogram.Path(command[-1]).is_absolute() else audio_spectrogram.Path(command[-1])
        output_path.write_bytes(b"png")
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(audio_spectrogram, "configured_binary", lambda _key: "ffmpeg")
    monkeypatch.setattr(audio_spectrogram.subprocess, "run", fake_run)
    monkeypatch.setattr(audio_spectrogram, "_add_header", lambda _p, title, subtitle, _names: header_calls.append((title, subtitle)))

    audio_file = tmp_path / "song.flac"
    audio_file.touch()
    result = audio_spectrogram.generate_spectrogram(0, "Track 1", "eng", 2, audio_file, tmp_path, 60, 1, "song")

    assert result == tmp_path / "spectrogram_source_01_stream_0.png"  # noqa: S101
    idx = recorded_cmd.index("-compression_level")
    assert recorded_cmd[idx + 1] == "0"  # noqa: S101
    assert len(header_calls) == 1  # noqa: S101


def test_process_audio_spectrograms_runs_parallel_bounded_and_preserves_order(tmp_path, monkeypatch):
    import asyncio
    import threading
    import time

    from src import audio_spectrogram
    from src.meta import Meta

    tracks = [tmp_path / f"track_{i:02d}.flac" for i in range(1, 5)]
    for t in tracks:
        t.write_bytes(b"flac")

    lock = threading.Lock()
    active_probes = 0
    max_probes = 0
    active_renders = 0
    max_renders = 0

    def fake_get_audio_streams(file_path):
        nonlocal active_probes, max_probes
        with lock:
            active_probes += 1
            max_probes = max(max_probes, active_probes)
        time.sleep(0.05)
        with lock:
            active_probes -= 1
        return [{"index": 0, "channels": 2, "tags": {"language": "eng", "title": audio_spectrogram.Path(file_path).stem}}]

    def fake_generate_spectrogram(stream_index, _label, _lang, _ch, _fp, output_dir, _dur, source_position, _name, _layout):
        nonlocal active_renders, max_renders
        with lock:
            active_renders += 1
            max_renders = max(max_renders, active_renders)
        # Earlier sources sleep longer so out-of-order completion tests deterministic ordering.
        time.sleep(0.03 * (5 - source_position))
        with lock:
            active_renders -= 1
        out = output_dir / f"spectrogram_source_{source_position:02d}_stream_{stream_index}.png"
        out.write_bytes(b"png")
        return out

    monkeypatch.setattr(audio_spectrogram, "get_audio_streams", fake_get_audio_streams)
    monkeypatch.setattr(audio_spectrogram, "generate_spectrogram", fake_generate_spectrogram)
    monkeypatch.setattr(audio_spectrogram, "_spectrogram_concurrency", lambda: 2)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="spec-parallel-test",
        category="MUSIC",
        filelist=[str(t) for t in tracks],
        unattended=True,
    )
    config = {"DEFAULT": {"audio_spectrogram_max_files": 12, "audio_spectrogram_duration": 10, "process_all_audio_spectrogram": True}}

    generated = asyncio.run(audio_spectrogram.process_audio_spectrograms(meta, config, uploadscreens_manager=None))

    expected = [
        "spectrogram_source_01_stream_0.png",
        "spectrogram_source_02_stream_0.png",
        "spectrogram_source_03_stream_0.png",
        "spectrogram_source_04_stream_0.png",
    ]
    assert [audio_spectrogram.Path(p).name for p in generated] == expected  # noqa: S101
    assert 2 <= max_probes <= 2  # noqa: S101
    assert 2 <= max_renders <= 2  # noqa: S101


def test_process_audio_spectrograms_renders_surround_streams_one_at_a_time(tmp_path, monkeypatch):
    import asyncio
    import threading
    import time

    from src import audio_spectrogram
    from src.meta import Meta

    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"mkv")
    lock = threading.Lock()
    active = 0
    max_active = 0
    layouts: list[str] = []

    def fake_generate_spectrogram(stream_index, _label, _lang, _ch, _fp, output_dir, _dur, _position, _name, layout):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            layouts.append(layout)
        time.sleep(0.03)
        with lock:
            active -= 1
        return output_dir / f"{stream_index}.png"

    streams = [{"index": index, "channels": 6, "channel_layout": "5.1(side)"} for index in range(1, 4)]
    monkeypatch.setattr(audio_spectrogram, "get_audio_streams", lambda _path: streams)
    monkeypatch.setattr(audio_spectrogram, "generate_spectrogram", fake_generate_spectrogram)
    monkeypatch.setattr(audio_spectrogram, "_spectrogram_concurrency", lambda: 4)

    meta = Meta(base_dir=str(tmp_path), uuid="spec-surround-test", category="MOVIE", filelist=[str(movie)], unattended=True)
    config = {"DEFAULT": {"process_all_audio_spectrogram": True}}
    generated = asyncio.run(audio_spectrogram.process_audio_spectrograms(meta, config))

    assert [audio_spectrogram.Path(path).name for path in generated] == ["1.png", "2.png", "3.png"]  # noqa: S101
    assert max_active == 1  # noqa: S101
    assert layouts == ["5.1(side)"] * 3  # noqa: S101
