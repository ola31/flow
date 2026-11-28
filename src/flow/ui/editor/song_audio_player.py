from __future__ import annotations

import random
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QRegion
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QSlider,
    QStyle, QVBoxLayout, QWidget
)

from flow.domain.song import Song
from flow.ui.icons import icon_qicon
from flow.ui.styles import ACCENT, ACCENT_HOVER, BG_ELEVATED, BG_HOVER, BORDER, FONT_SM, SP_SM, SP_LG, TEXT_PRIMARY, TEXT_SECONDARY


FADE_MS = 400
QUEUE_ROWS = 5          # rows shown before the reservation list scrolls


class _RoundButton(QPushButton):
    """Paint the circle with antialiasing, independent of inherited QSS."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ACCENT_HOVER if self.underMouse() else ACCENT))
        painter.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        size = self.iconSize()
        self.icon().paint(painter, (self.width() - size.width()) // 2,
                          (self.height() - size.height()) // 2,
                          size.width(), size.height())


def _pause_icon() -> QIcon:
    pixmap = QPixmap(44, 44)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.fillRect(6, 5, 3, 12, QColor(TEXT_PRIMARY))
    painter.fillRect(13, 5, 3, 12, QColor(TEXT_PRIMARY))
    painter.end()
    return QIcon(pixmap)


class SongAudioPlayer(QWidget):
    """Mouse-only local audio controls; never capture slide navigation focus."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._expanded = False
        self._files: list[Path] = []
        self._index = 0
        # Shuffle walks a permutation instead of the file order, so every track
        # is heard once before any repeats.
        self._shuffle_on = False
        self._order: list[int] = []
        self._pos = 0
        # A reservation overrides the next step once, without cutting playback.
        self._queued: int | None = None
        # Output volume is the slider times this fade gain, so a crossfade and
        # the user's slider never fight over the same value.
        self._gain = 1.0
        self._fade: QVariantAnimation | None = None
        self._queue_popup: QListWidget | None = None
        self._player: QMediaPlayer | None = None
        self._output: QAudioOutput | None = None
        self._devices: QMediaDevices | None = None
        self._duration = 0
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SP_SM)
        self._panel = QFrame(self)
        self._panel.setObjectName("songAudioPanel")
        self._panel.setStyleSheet(
            f"QFrame#songAudioPanel {{ background: {BG_ELEVATED}; "
            f"border: 1px solid {BORDER}; border-radius: 12px; }}"
            f"QLabel {{ background: transparent; border: none; color: {TEXT_SECONDARY}; "
            f"font-size: {FONT_SM}px; }}"
            "QSlider { background: transparent; border: none; }"
            f"QPushButton {{ background: transparent; border: none; "
            "border-radius: 16px; padding: 0px; }"
            f"QPushButton:hover {{ background: {BG_HOVER}; }}"
        )
        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(SP_LG, SP_LG, SP_LG, SP_LG)
        panel_layout.setSpacing(SP_SM)
        tracks = QHBoxLayout()
        nextup = QHBoxLayout()
        transport = QHBoxLayout()
        progress = QHBoxLayout()
        timing = QHBoxLayout()
        for row in (tracks, nextup, progress, timing, transport):
            row.setSpacing(SP_SM)
            panel_layout.addLayout(row)
        root.addWidget(self._panel)
        self._fab = _RoundButton(self)
        self._fab.setFixedSize(44, 44)
        self._fab.setIconSize(QSize(22, 22))
        self._fab.setStyleSheet(
            "QPushButton { background: transparent; border: none; padding: 0px; }"
        )
        self._fab.setAccessibleName("음원 플레이어 펼치기 또는 접기")
        self._fab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._fab.installEventFilter(self)
        self._fab.clicked.connect(lambda: self.set_expanded(not self._expanded))
        root.addWidget(self._fab, 0, Qt.AlignmentFlag.AlignRight)
        self._previous = QPushButton()
        self._next = QPushButton()
        self._name = QLabel()
        self._name.setMinimumWidth(0)
        self._name.setStyleSheet(
            f"background: transparent; color: {TEXT_PRIMARY}; border: none;"
        )
        self._next_up = QLabel()
        self._next_up.setMinimumWidth(0)
        self._next_up.hide()
        self._play = _RoundButton()
        self._stop = QPushButton()
        self._shuffle = QPushButton("랜덤")
        self._shuffle.setCheckable(True)
        self._shuffle.setFixedHeight(32)
        self._shuffle.setMinimumWidth(48)
        self._shuffle.setStyleSheet(
            f"QPushButton {{ background: transparent; border: 1px solid {BORDER}; "
            f"border-radius: 12px; padding: 0 {SP_SM}px; color: {TEXT_SECONDARY}; "
            f"font-size: {FONT_SM}px; }}"
            f"QPushButton:hover {{ background: {BG_HOVER}; }}"
            f"QPushButton:checked {{ background: {ACCENT}; border-color: {ACCENT}; "
            f"color: {TEXT_PRIMARY}; }}"
        )
        self._queue = QPushButton()
        self._queue.setCheckable(True)
        self._queue.setFixedSize(32, 32)
        self._queue.setIconSize(QSize(18, 18))
        self._queue.setIcon(icon_qicon("queue_music", 18, TEXT_SECONDARY))
        self._queue.setStyleSheet(
            f"QPushButton {{ background: transparent; border: 1px solid {BORDER}; "
            "border-radius: 16px; padding: 0px; }"
            f"QPushButton:hover {{ background: {BG_HOVER}; }}"
            f"QPushButton:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}"
        )
        for button in (self._previous, self._next, self._play, self._stop):
            button.setFixedSize(32, 32)
            button.setIconSize(QSize(18, 18))
        self._play.setFixedSize(40, 40)
        self._play.setIconSize(QSize(22, 22))
        self._previous.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaSkipBackward))
        self._next.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaSkipForward))
        self._stop.setIcon(icon_qicon("refresh", 18, TEXT_SECONDARY))
        for button, title in ((self._previous, "이전 음원"),
                              (self._next, "다음 음원"),
                              (self._stop, "처음부터 재생"),
                              (self._shuffle, "랜덤 순서로 재생"),
                              (self._queue, "다음곡 예약")):
            button.setToolTip(title)
            button.setAccessibleName(title)
        self._seek = QSlider(Qt.Orientation.Horizontal)
        self._seek.setRange(0, 0)
        self._seek.setEnabled(False)
        self._seek.setFixedHeight(18)
        self._seek.setStyleSheet(
            "QSlider { background: transparent; border: none; }"
            f"QSlider::groove:horizontal {{ height: 3px; background: {BORDER}; border-radius: 1px; }}"
            f"QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 1px; }}"
            f"QSlider::handle:horizontal {{ background: {TEXT_PRIMARY}; width: 10px; "
            "height: 10px; margin: -4px 0; border-radius: 5px; }"
        )
        self._time = QLabel("0:00 / 0:00")
        self._message = QLabel()
        self._message.setStyleSheet(f"color: {TEXT_SECONDARY};")
        volume_row = QHBoxLayout()
        volume_row.setSpacing(SP_SM)
        volume_label = QLabel("볼륨")
        self._volume = QSlider(Qt.Orientation.Horizontal)
        self._volume.setRange(0, 100)
        self._volume.setValue(100)
        self._volume.setFixedHeight(18)
        self._volume.setStyleSheet(self._seek.styleSheet())
        self._volume.setAccessibleName("음원 볼륨")
        self._volume.setToolTip("Flow 음원 볼륨 · 시스템 볼륨은 유지됩니다")
        self._volume_value = QLabel("100%")
        self._volume_value.setFixedWidth(40)
        self._volume_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        volume_row.addWidget(volume_label)
        volume_row.addWidget(self._volume, 1)
        volume_row.addWidget(self._volume_value)
        panel_layout.addLayout(volume_row)
        self._volume.valueChanged.connect(self._set_volume)
        for control in (self._previous, self._name, self._next_up, self._next,
                        self._play, self._stop, self._shuffle, self._queue,
                        self._seek, self._time, self._message, self._volume):
            control.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            control.installEventFilter(self)
        tracks.addWidget(self._name, 1)
        nextup.addWidget(self._next_up, 1)
        transport.addStretch()
        transport.addWidget(self._previous)
        transport.addWidget(self._play)
        transport.addWidget(self._stop)
        transport.addWidget(self._next)
        transport.addStretch()
        transport.addWidget(self._queue)
        transport.addWidget(self._shuffle)
        progress.addWidget(self._seek, 1)
        timing.addWidget(self._message, 1)
        timing.addWidget(self._time)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._previous.clicked.connect(lambda: self._change_track(-1))
        self._next.clicked.connect(lambda: self._change_track(1))
        self._play.clicked.connect(self._toggle_play)
        self._stop.clicked.connect(self._restart)
        self._shuffle.toggled.connect(self._set_shuffle)
        self._queue.clicked.connect(self._show_queue_menu)
        self._seek.sliderMoved.connect(self._preview_position)
        self._seek.sliderReleased.connect(self._seek_to_position)
        self._seek.actionTriggered.connect(self._seek_action)
        if parent is not None:
            parent.installEventFilter(self)
        self._state_changed(QMediaPlayer.PlaybackState.StoppedState)
        self.set_expanded(False)
        self.hide()

    def set_expanded(self, expanded: bool) -> None:
        # Hide only the panel, never the player: collapsing must keep playback.
        self._expanded = expanded
        self._panel.setVisible(expanded)
        self._place_overlay()

    def _place_overlay(self) -> None:
        parent = self.parentWidget()
        width = min(320, max(44, parent.width() - 24)) if parent else 320
        # Recompute the panel before measuring it: a row that was just shown or
        # hidden leaves a stale sizeHint, and the overlay would keep the wrong
        # height and overlap whatever sits below it.
        panel_layout = self._panel.layout()
        if panel_layout is not None:
            panel_layout.invalidate()
            panel_layout.activate()
        height = self._panel.sizeHint().height() + SP_SM + 44
        self.setFixedSize(width if self._expanded else 44,
                          height if self._expanded else 44)
        self.layout().activate()
        # The transparent area beside the round button must pass clicks through.
        # Keep the antialiased edge intact; an elliptical QRegion is pixelated.
        mask = QRegion(self._fab.geometry())
        if self._expanded:
            mask |= QRegion(self._panel.geometry())
        self.setMask(mask)
        if parent is not None:
            self.move(max(0, parent.width() - self.width() - 12),
                      max(0, parent.height() - self.height() - 12))
            self.raise_()
        self._update_track_title()
        self._update_next_up()

    def _update_track_title(self) -> None:
        title = self._files[self._index].stem if self._files else ""
        self._name.setText(self._name.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, max(0, self.width() - 2 * SP_LG)
        ))

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget():
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                self._place_overlay()
            return False
        # No keyboard activation even if a control receives a synthetic key.
        # ShortcutOverride is deliberately untouched: application shortcuts win.
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
                            QEvent.Type.Wheel):
            return True
        return super().eventFilter(watched, event)

    def set_song(self, song: Song | None) -> None:
        files = song.audio_files if song else []
        if files != self._files:
            self.stop()
            self._files = files
            self._index = 0
            self._queued = None
            self._reshuffle(keep_current=True)
            self._refresh_track()
            self.set_expanded(False)
        self.setVisible(bool(files))
        self._place_overlay()

    def _refresh_track(self) -> None:
        self._name.setToolTip(self._files[self._index].name if self._files else "")
        self._update_track_title()
        self._previous.setVisible(len(self._files) > 1)
        self._next.setVisible(len(self._files) > 1)
        self._shuffle.setVisible(len(self._files) > 1)
        self._queue.setVisible(len(self._files) > 1)
        self._refresh_queue_button()
        self._message.clear()

    def _show_queue_menu(self) -> None:
        """Pick what plays after the current track, without interrupting it."""
        if not self._files:
            return
        if self._queue_popup is not None:
            self._queue_popup.close()
        popup = QListWidget(self)
        self._queue_popup = popup
        popup.setWindowFlags(Qt.WindowType.Popup)
        popup.setStyleSheet(
            f"QListWidget {{ background: {BG_ELEVATED}; border: 1px solid {BORDER}; "
            f"border-radius: 8px; color: {TEXT_PRIMARY}; font-size: {FONT_SM}px; "
            f"outline: none; padding: {SP_SM}px; }}"
            f"QListWidget::item {{ padding: {SP_SM}px; border-radius: 6px; }}"
            f"QListWidget::item:hover {{ background: {BG_HOVER}; }}"
            f"QListWidget::item:selected {{ background: {ACCENT}; }}"
        )
        # Mouse-only players need a visible way out; Esc alone is not enough.
        close = QListWidgetItem("닫기")
        close.setData(Qt.ItemDataRole.UserRole, -2)
        popup.addItem(close)
        if self._queued is not None:
            clear = QListWidgetItem("예약 해제")
            clear.setData(Qt.ItemDataRole.UserRole, -1)
            popup.addItem(clear)
        for i, path in enumerate(self._files):
            if i == self._queued:
                mark = "◆ "
            elif i == self._index:
                mark = "▶ "
            else:
                mark = "    "
            item = QListWidgetItem(mark + path.stem)
            item.setData(Qt.ItemDataRole.UserRole, i)
            popup.addItem(item)
        popup.itemClicked.connect(lambda chosen: self._pick_queued(popup, chosen))
        # Cap the height so a long folder scrolls inside the list, and never
        # let the popup run off the top of the screen.
        row = popup.sizeHintForRow(0) if popup.count() else 24
        wanted = min(QUEUE_ROWS, popup.count()) * row + 4 * SP_SM
        top_left = self._queue.mapToGlobal(self._queue.rect().topLeft())
        bottom_right = self._queue.mapToGlobal(self._queue.rect().bottomRight())
        screen = self.screen()
        area = screen.availableGeometry() if screen is not None else None
        top = area.top() if area is not None else 0
        height = max(row + 4 * SP_SM, min(wanted, top_left.y() - top - SP_SM))
        width = max(240, self._panel.width() - 2 * SP_LG)
        popup.setFixedHeight(height)
        popup.setFixedWidth(width)
        popup.scrollToItem(popup.item(min(popup.count() - 1, self._index)))
        # The player is anchored bottom-right, so grow leftward and upward and
        # keep the whole popup inside the screen.
        x, y = bottom_right.x() - width, top_left.y() - height - SP_SM
        if area is not None:
            x = max(area.left(), min(x, area.right() - width))
            y = max(area.top(), y)
        popup.move(x, y)
        popup.show()
        # Clicking the button already toggled it; restore what is really booked
        # so dismissing without choosing does not leave it lit.
        self._refresh_queue_button()

    def _pick_queued(self, popup: QListWidget, item: QListWidgetItem) -> None:
        index = item.data(Qt.ItemDataRole.UserRole)
        choice = -2 if index is None else int(index)
        if choice != -2:        # -2 ("닫기") leaves the booking untouched
            self._set_queued(None if choice < 0 else choice)
        popup.close()

    def _set_queued(self, index: int | None) -> None:
        self._queued = index
        self._refresh_queue_button()

    def _refresh_queue_button(self) -> None:
        index = self._queued
        if index is not None and index >= len(self._files):
            index = None
        pending = index is not None
        self._queue.setChecked(pending)
        if index is not None:
            title = self._files[index].stem
            self._queue.setToolTip(f"다음곡: {title}")
            self._next_up.setToolTip(f"다음곡: {title}")
        else:
            self._queue.setToolTip("다음곡 예약")
        was_visible = not self._next_up.isHidden()
        self._next_up.setVisible(pending)
        if pending:
            self._update_next_up()
        if was_visible != pending:
            # The extra row changes the panel height; without this the overlay
            # keeps its old fixed size and the controls below it overlap.
            self._place_overlay()

    def _update_next_up(self) -> None:
        index = self._queued
        if index is None or index >= len(self._files):
            return
        text = f"다음곡 ▸ {self._files[index].stem}"
        room = self.width() - 2 * SP_LG
        # Before the first layout there is no width to measure; eliding then
        # would leave nothing but an ellipsis.
        self._next_up.setText(
            self._next_up.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideRight, room
            ) if room > 40 else text
        )

    def _goto(self, index: int) -> None:
        """Jump straight to a track, keeping the shuffle cycle in step."""
        self.stop()
        self._index = index
        if self._shuffle_on and index in self._order:
            self._pos = self._order.index(index)
        self._refresh_track()

    def _set_shuffle(self, enabled: bool) -> None:
        # Toggling must not interrupt what is playing; only the queue changes.
        self._shuffle_on = enabled
        self._reshuffle(keep_current=True)

    def _reshuffle(self, keep_current: bool) -> None:
        """Lay out a fresh permutation of every track."""
        indices = list(range(len(self._files)))
        random.shuffle(indices)
        if keep_current and self._index in indices:
            indices.remove(self._index)
            indices.insert(0, self._index)
        elif len(indices) > 1 and indices[0] == self._index:
            # Starting a new cycle on the track that just played sounds broken.
            indices.append(indices.pop(0))
        self._order = indices
        self._pos = 0

    def _step(self, offset: int) -> None:
        if self._shuffle_on and len(self._files) > 1:
            pos = self._pos + offset
            if pos >= len(self._order):
                self._reshuffle(keep_current=False)
            elif pos < 0:
                self._pos = len(self._order) - 1
            else:
                self._pos = pos
            self._index = self._order[self._pos]
        else:
            self._index = (self._index + offset) % len(self._files)

    def _change_track(self, offset: int) -> None:
        """Carry the current state over: playing crossfades, stopped stays stopped."""
        if not self._files:
            return
        if self._is_playing():
            self._run_fade(self._gain, 0.0, lambda: self._crossfade_into(offset))
            return
        self.stop()
        self._step(offset)
        self._refresh_track()

    def _crossfade_into(self, offset: int) -> None:
        self.stop()
        self._step(offset)
        self._refresh_track()
        self._set_gain(0.0)
        self._toggle_play()
        self._run_fade(0.0, 1.0)

    def _ensure_player(self) -> QMediaPlayer:
        # No audio device/backend is opened until the user clicks Play.
        if self._player is None:
            self._devices = QMediaDevices(self)
            self._devices.audioOutputsChanged.connect(self._sync_output_device)
            self._output = QAudioOutput(self)
            self._sync_output_device()
            self._set_volume(self._volume.value())
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._output)
            self._player.playbackStateChanged.connect(self._state_changed)
            self._player.durationChanged.connect(self._duration_changed)
            self._player.positionChanged.connect(self._position_changed)
            self._player.seekableChanged.connect(self._seek.setEnabled)
            self._player.mediaStatusChanged.connect(self._media_status_changed)
            self._player.errorOccurred.connect(self._error)
        return self._player

    def _media_status_changed(self, status) -> None:
        """Chain to the next track so a folder of audio plays unattended."""
        if status != QMediaPlayer.MediaStatus.EndOfMedia:
            return
        if len(self._files) <= 1:
            return
        # stop() clears the source and re-enters this slot; leave it first.
        QTimer.singleShot(0, self._play_next)

    def _play_next(self) -> None:
        if not self._files:
            return
        # The track already ended, so there is nothing to fade out of and the
        # state-preserving path in _change_track does not apply here.
        queued, self._queued = self._queued, None
        if queued is not None and queued < len(self._files):
            self._goto(queued)
        else:
            self.stop()
            self._step(1)
            self._refresh_track()
        self._toggle_play()

    def _sync_output_device(self) -> None:
        """Follow system output changes (Bluetooth/USB) without changing volume."""
        if self._output is not None:
            device = QMediaDevices.defaultAudioOutput()
            if self._output.device() != device:
                self._output.setDevice(device)

    def _set_volume(self, value: int) -> None:
        self._volume_value.setText(f"{value}%")
        self._apply_volume()

    def _apply_volume(self) -> None:
        if self._output is not None:
            # Adjust only this media output's gain, never the system mixer.
            self._output.setVolume(self._volume.value() / 100.0 * self._gain)

    def _set_gain(self, value) -> None:
        self._gain = max(0.0, min(1.0, float(value)))
        self._apply_volume()

    def _is_playing(self) -> bool:
        return (self._player is not None
                and self._player.playbackState()
                == QMediaPlayer.PlaybackState.PlayingState)

    def _run_fade(self, start: float, end: float, on_done=None) -> None:
        if self._fade is not None:
            self._fade.stop()
        self._set_gain(start)
        fade = QVariantAnimation(self)
        fade.setStartValue(float(start))
        fade.setEndValue(float(end))
        fade.setDuration(FADE_MS)
        fade.valueChanged.connect(self._set_gain)
        # Land exactly on the target: a very short duration may emit no value,
        # and stopping short of 1.0 would leave playback silent.
        fade.finished.connect(lambda: self._set_gain(end))
        if on_done is not None:
            fade.finished.connect(on_done)
        self._fade = fade
        fade.start()

    def _toggle_play(self) -> None:
        if not self._files:
            return
        player = self._ensure_player()
        self._sync_output_device()
        if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            player.pause()
            return
        path = self._files[self._index]
        if not path.is_file():
            self._error(None, "음원 파일이 없습니다. 곡 폴더를 확인하세요.")
            return
        self._message.clear()
        source = QUrl.fromLocalFile(str(path))
        if player.source() != source:
            player.setSource(source)
        if player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
            player.setPosition(0)
        player.play()

    def stop(self) -> None:
        # Drop any fade in flight: the next play must start at full volume.
        if self._fade is not None:
            self._fade.stop()
            self._fade = None
        self._set_gain(1.0)
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self._state_changed(QMediaPlayer.PlaybackState.StoppedState)
        self._duration_changed(0)
        self._position_changed(0)
        self._seek.setEnabled(False)

    def _restart(self) -> None:
        self.stop()
        self._toggle_play()

    def _state_changed(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self._fab.setIcon(icon_qicon("play" if playing else "music_note", 22, TEXT_PRIMARY))
        self._fab.setToolTip("음원 재생 중 · 플레이어 펼치기/접기" if playing else "음원 플레이어 펼치기/접기")
        title = "일시정지" if playing else "재생"
        self._play.setToolTip(title)
        self._play.setAccessibleName(title)
        self._play.setIcon(
            _pause_icon()
            if playing else icon_qicon("play", 22, TEXT_PRIMARY)
        )

    @staticmethod
    def _clock(milliseconds: int) -> str:
        seconds = max(0, milliseconds) // 1000
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _duration_changed(self, duration: int) -> None:
        self._duration = duration
        self._seek.setRange(0, duration)
        self._preview_position(self._seek.value())

    def _preview_position(self, position: int) -> None:
        self._time.setText(f"{self._clock(position)} / {self._clock(self._duration)}")

    def _position_changed(self, position: int) -> None:
        if not self._seek.isSliderDown():
            self._seek.setValue(position)
            self._preview_position(position)

    def _seek_to_position(self) -> None:
        if self._player is not None and self._player.isSeekable():
            self._player.setPosition(self._seek.sliderPosition())

    def _seek_action(self, action: int) -> None:
        if not self._seek.isSliderDown():
            self._seek_to_position()

    def _error(self, error, message: str) -> None:
        self.stop()
        self._message.setText("재생 실패")
        self._message.setToolTip(message)

    def hideEvent(self, event) -> None:
        self.stop()
        super().hideEvent(event)
