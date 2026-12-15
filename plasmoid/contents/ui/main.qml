/*
 * Songtext, Fortschritt und Steuerung von jellyfin-client-lite im Panel.
 *
 * Die App schreibt nach $XDG_RUNTIME_DIR/jellyfin-client-lite/ (siehe
 * jfclite/nowplaying.py):
 *   now-playing.json  Titel, Position, Pause ... (einmal pro Sekunde)
 *   lyrics.json       ganzer Songtext des Titels
 *   cover-<id>.jpg    Cover
 * Gelesen wird nur, solange der Prozess mit der PID darin läuft - nach einem
 * Absturz bleibt so kein alter Songtext stehen. Zwischen zwei Meldungen
 * zählt das Widget die Position selbst weiter (für Balken und Zeilenwechsel).
 *
 * Steuern (Vorspulen, Weiter/Zurück, Pause) geht über MPRIS - gezielt an den
 * mpv-Prozess der App (mpv_pid), nicht an irgendeinen anderen mpv.
 */
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasma5support as Plasma5Support
import org.kde.kirigami as Kirigami

PlasmoidItem {
    id: root

    readonly property string dirCommand:
        'if [ -n "$XDG_RUNTIME_DIR" ]; then d="$XDG_RUNTIME_DIR/jellyfin-client-lite"; '
        + 'else d="${XDG_CACHE_HOME:-$HOME/.cache}/jellyfin-client-lite"; fi; '

    readonly property string readCommand: dirCommand
        + 'f="$d/now-playing.json"; [ -f "$f" ] || exit 0; c=$(head -c 65536 "$f"); '
        + 'p=$(printf %s "$c" | grep -o \'"pid": *[0-9]*\' | grep -o \'[0-9]*$\'); '
        + '[ -n "$p" ] && [ -d "/proc/$p" ] && printf %s "$c"'

    readonly property string lyricsCommand: dirCommand + 'head -c 1048576 "$d/lyrics.json" # lyrics'

    property var np: null  // now-playing.json, null = App läuft nicht
    property string lastOut: ""
    property var lyricLines: []  // [[Startzeit oder null, Text], ...]
    property string lyricsId: ""  // Titel, zu dem lyricLines gehören
    property real position: 0  // weitergezählt, in Sekunden
    property int commandCounter: 0

    readonly property bool german: Qt.locale().name.startsWith("de")
    function tr(de, en) { return german ? de : en }

    readonly property bool vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
    readonly property bool editMode: Plasmoid.containment && Plasmoid.containment.corona
                                     ? Plasmoid.containment.corona.editMode : false

    readonly property bool hasLyrics: np !== null && lyricsId === np.id && lyricLines.length > 0
    readonly property bool synced: hasLyrics && lyricLines.every(l => l[0] !== null)
    readonly property real duration: np ? np.duration : 0
    readonly property real progress: duration > 0 ? Math.min(1, position / duration) : 0
    readonly property bool paused: np ? np.paused : true
    readonly property bool canControl: np !== null && !!np.mpv_pid

    // Aktuelle Zeile aus der weitergezählten Position - genauer als die
    // sekündliche Meldung der App
    readonly property int lyricIndex: {
        if (!synced)
            return -1
        let index = -1
        for (let i = 0; i < lyricLines.length; i++) {
            if (lyricLines[i][0] <= position + 0.15)
                index = i
            else
                break
        }
        return index
    }

    readonly property string trackText: np
        ? (np.artist ? np.title + " – " + np.artist : np.title) : ""

    // Was in der Leiste steht
    readonly property string shownText: {
        if (!np)
            return ""
        if (synced && lyricIndex >= 0)
            return lyricLines[lyricIndex][1] || "♪"
        if (!hasLyrics && np.synced && np.line)
            return np.line  // Songtext noch nicht gelesen: Zeile der App
        if (synced || hasLyrics || Plasmoid.configuration.showTrackWithoutLyrics)
            return "♪  " + trackText
        return ""
    }

    readonly property bool idle: shownText === ""
    readonly property bool hidden: idle && Plasmoid.configuration.hideWhenIdle && !editMode

    Plasmoid.status: idle ? PlasmaCore.Types.PassiveStatus : PlasmaCore.Types.ActiveStatus
    Plasmoid.icon: "jellyfin-client-lite"
    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground | PlasmaCore.Types.ConfigurableBackground

    switchWidth: Kirigami.Units.gridUnit * 20
    switchHeight: Kirigami.Units.gridUnit * 20

    toolTipMainText: np ? np.title : "Jellyfin Client Lite"
    toolTipSubText: np
        ? [np.artist, formatTime(position) + " / " + formatTime(duration)
           + (paused ? tr("  (pausiert)", "  (paused)") : "")].filter(s => s).join("\n")
        : tr("Läuft gerade nicht", "Not running")

    function formatTime(seconds) {
        seconds = Math.max(0, Math.floor(seconds || 0))
        const s = seconds % 60
        return Math.floor(seconds / 60) + ":" + (s < 10 ? "0" : "") + s
    }

    function run(cmd) {
        if (!executable.connectedSources.includes(cmd))
            executable.connectSource(cmd)
    }

    // MPRIS-Methode an den mpv der App schicken (per PID gesucht)
    function mpris(method, args) {
        const pid = parseInt(np && np.mpv_pid)
        if (!pid)
            return
        commandCounter++
        run('pid=' + pid + '; for n in $(dbus-send --session --print-reply --dest=org.freedesktop.DBus / '
            + 'org.freedesktop.DBus.ListNames | grep -o \'org\\.mpris\\.MediaPlayer2\\.mpv[^"]*\'); do '
            + 'p=$(dbus-send --session --print-reply --dest=org.freedesktop.DBus / '
            + 'org.freedesktop.DBus.GetConnectionUnixProcessID string:$n 2>/dev/null | awk \'/uint32/{print $2}\'); '
            + 'if [ "$p" = "$pid" ]; then exec dbus-send --session --type=method_call --dest=$n '
            + '/org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player.' + method + (args ? ' ' + args : '')
            + '; fi; done # ' + commandCounter)
    }

    function playPause() {
        mpris("PlayPause")
        if (np)  // sofort umschalten, die App meldet es spätestens in 1 s
            np = Object.assign({}, np, { paused: !np.paused, position: position, updated: Date.now() / 1000 })
    }

    function next() { mpris("Next") }
    function previous() { mpris("Previous") }

    function seekTo(seconds) {
        if (!np)
            return
        seconds = Math.max(0, Math.min(seconds, Math.max(0, duration - 1)))
        mpris("Seek", "int64:" + Math.round((seconds - position) * 1000000))
        // Bis die App die neue Position meldet, nicht zurückspringen
        np = Object.assign({}, np, { position: seconds, updated: Date.now() / 1000 })
        position = seconds
    }

    function updatePosition() {
        if (!np) {
            position = 0
            return
        }
        let pos = np.position
        if (!np.paused)
            pos += Math.max(0, Date.now() / 1000 - np.updated)
        position = duration > 0 ? Math.min(pos, duration) : pos
    }

    onNpChanged: {
        updatePosition()
        if (np && np.lyrics && np.lyrics !== lyricsId)
            run(lyricsCommand)
        else if (!np || !np.lyrics) {
            lyricLines = []
            lyricsId = ""
        }
    }

    Plasma5Support.DataSource {
        id: executable
        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            disconnectSource(sourceName)
            const out = (data["stdout"] || "").trim()
            if (sourceName === root.readCommand) {
                if (out === root.lastOut)
                    return  // unverändert - nichts neu berechnen
                root.lastOut = out
                if (!out) {
                    root.np = null
                    return
                }
                try {
                    root.np = JSON.parse(out)
                } catch (e) {
                    // gerade halb geschrieben o.ä. - beim nächsten Mal wieder
                }
            } else if (sourceName === root.lyricsCommand) {
                try {
                    const lyrics = JSON.parse(out)
                    if (root.np && lyrics.id === root.np.id) {
                        root.lyricLines = lyrics.lines || []
                        root.lyricsId = lyrics.id
                    }
                } catch (e) {
                }
            }
        }
    }

    Timer {
        interval: 500
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.run(root.readCommand)
    }

    Timer {  // Position weiterzählen
        interval: 200
        running: root.np !== null && !root.np.paused
        repeat: true
        onTriggered: root.updatePosition()
    }

    compactRepresentation: CompactView {}
    fullRepresentation: PopupView {}
}
