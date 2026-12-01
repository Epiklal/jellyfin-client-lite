// Fenster beim Klick: Cover, Titel, Vorspul-Balken, Knöpfe und ganzer Songtext
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.components as PlasmaComponents
import org.kde.plasma.extras as PlasmaExtras
import org.kde.kirigami as Kirigami

PlasmaExtras.Representation {
    id: popup

    Layout.minimumWidth: Kirigami.Units.gridUnit * 20
    Layout.preferredWidth: Kirigami.Units.gridUnit * 24
    Layout.minimumHeight: Kirigami.Units.gridUnit * 14
    Layout.preferredHeight: Kirigami.Units.gridUnit * (root.hasLyrics ? 30 : 16)

    collapseMarginsHint: true

    // App läuft nicht
    PlasmaExtras.PlaceholderMessage {
        anchors.centerIn: parent
        width: parent.width - Kirigami.Units.gridUnit * 2
        visible: root.np === null
        iconName: "jellyfin-client-lite"
        text: root.tr("jellyfin-client-lite läuft gerade nicht", "jellyfin-client-lite is not running")
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Kirigami.Units.largeSpacing
        spacing: Kirigami.Units.largeSpacing
        visible: root.np !== null

        // Ganzer Songtext, aktuelle Zeile mittig und hervorgehoben
        PlasmaComponents.ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: root.hasLyrics

            ListView {
                id: lyricsView
                model: root.lyricLines
                clip: true
                spacing: Kirigami.Units.smallSpacing
                currentIndex: root.lyricIndex
                highlight: Item {}
                // Weich zur nächsten Zeile gleiten statt springen
                highlightMoveDuration: Kirigami.Units.veryLongDuration * 2
                highlightMoveVelocity: -1
                highlightRangeMode: root.synced ? ListView.ApplyRange : ListView.NoHighlightRange
                preferredHighlightBegin: height / 2 - Kirigami.Units.gridUnit
                preferredHighlightEnd: height / 2 + Kirigami.Units.gridUnit
                // Platz oben und unten, damit auch die erste und letzte Zeile
                // in die Mitte gleiten können
                header: Item { width: 1; height: root.synced ? lyricsView.height / 2 - Kirigami.Units.gridUnit : 0 }
                footer: Item { width: 1; height: root.synced ? lyricsView.height / 2 - Kirigami.Units.gridUnit : 0 }

                delegate: PlasmaComponents.Label {
                    required property var modelData
                    required property int index
                    readonly property bool current: index === root.lyricIndex

                    width: ListView.view.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: modelData[1] || "♪"
                    color: current ? Kirigami.Theme.highlightColor : Kirigami.Theme.textColor
                    opacity: !root.synced || current ? 1 : 0.55
                    scale: current ? 1.08 : 1
                    Behavior on color { ColorAnimation { duration: Kirigami.Units.veryLongDuration } }
                    Behavior on opacity { NumberAnimation { duration: Kirigami.Units.veryLongDuration } }
                    Behavior on scale {
                        NumberAnimation { duration: Kirigami.Units.veryLongDuration; easing.type: Easing.OutCubic }
                    }

                    // Zeile anklicken = dorthin springen
                    MouseArea {
                        anchors.fill: parent
                        enabled: root.synced && root.canControl
                        cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onClicked: root.seekTo(modelData[0])
                    }
                }
            }
        }

        PlasmaComponents.Label {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: !root.hasLyrics
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.Wrap
            opacity: 0.6
            text: root.np && root.np.lyrics === root.np.id
                ? root.tr("Kein Songtext vorhanden.", "No lyrics available.")
                : root.tr("Lade Songtext ...", "Loading lyrics ...")
        }
        Kirigami.Separator {
            Layout.fillWidth: true
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Kirigami.Units.largeSpacing

            Item {
                Layout.preferredWidth: Kirigami.Units.gridUnit * 5
                Layout.preferredHeight: Kirigami.Units.gridUnit * 5

                Image {
                    id: cover
                    anchors.fill: parent
                    source: root.np && root.np.cover ? "file://" + root.np.cover : ""
                    fillMode: Image.PreserveAspectCrop
                    sourceSize.width: width * Screen.devicePixelRatio
                    sourceSize.height: height * Screen.devicePixelRatio
                    asynchronous: true
                    smooth: true
                    visible: status === Image.Ready
                }
                Kirigami.Icon {
                    anchors.fill: parent
                    anchors.margins: Kirigami.Units.largeSpacing
                    visible: cover.status !== Image.Ready
                    source: "media-album-cover"
                    fallback: "jellyfin-client-lite"
                    opacity: 0.6
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0

                Kirigami.Heading {
                    Layout.fillWidth: true
                    level: 3
                    text: root.np ? root.np.title : ""
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: root.np ? root.np.artist : ""
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    visible: text !== ""
                }
                PlasmaComponents.Label {
                    Layout.fillWidth: true
                    text: root.np ? root.np.album : ""
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    opacity: 0.7
                    visible: text !== ""
                }
            }
        }

        // Vorspul-Balken
        RowLayout {
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing

            PlasmaComponents.Label {
                text: root.formatTime(slider.pressed ? slider.value : root.position)
                font.features: { "tnum": 1 }
                opacity: 0.8
            }
            PlasmaComponents.Slider {
                id: slider
                Layout.fillWidth: true
                from: 0
                to: Math.max(1, root.duration)
                enabled: root.canControl && root.duration > 0
                onPressedChanged: if (!pressed) root.seekTo(value)

                Binding on value {
                    when: !slider.pressed
                    value: root.position
                    restoreMode: Binding.RestoreNone
                }
            }
            PlasmaComponents.Label {
                text: root.formatTime(root.duration)
                font.features: { "tnum": 1 }
                opacity: 0.8
            }
        }

        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            spacing: Kirigami.Units.largeSpacing
            enabled: root.canControl

            PlasmaComponents.ToolButton {
                icon.name: "media-skip-backward"
                display: PlasmaComponents.AbstractButton.IconOnly
                text: root.tr("Zurück", "Previous")
                onClicked: root.previous()
                PlasmaComponents.ToolTip.text: text
                PlasmaComponents.ToolTip.visible: hovered
            }
            PlasmaComponents.ToolButton {
                icon.name: root.paused ? "media-playback-start" : "media-playback-pause"
                icon.width: Kirigami.Units.iconSizes.medium
                icon.height: Kirigami.Units.iconSizes.medium
                display: PlasmaComponents.AbstractButton.IconOnly
                text: root.paused ? root.tr("Abspielen", "Play") : root.tr("Pause", "Pause")
                onClicked: root.playPause()
                PlasmaComponents.ToolTip.text: text
                PlasmaComponents.ToolTip.visible: hovered
            }
            PlasmaComponents.ToolButton {
                icon.name: "media-skip-forward"
                display: PlasmaComponents.AbstractButton.IconOnly
                text: root.tr("Weiter", "Next")
                onClicked: root.next()
                PlasmaComponents.ToolTip.text: text
                PlasmaComponents.ToolTip.visible: hovered
            }
        }

    }
}
