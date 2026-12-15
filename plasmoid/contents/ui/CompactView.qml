// In der Leiste: aktuelle Zeile und darunter ein dünner Fortschrittsbalken
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami

MouseArea {
    id: compact

    // Die Leiste richtet sich nach minimumWidth - daher alle drei gleich
    readonly property int length: root.hidden ? 0
        : root.vertical || root.idle ? Kirigami.Units.iconSizes.medium
        : Plasmoid.configuration.widgetWidth
    Layout.minimumWidth: root.vertical ? -1 : length
    Layout.preferredWidth: root.vertical ? -1 : length
    Layout.maximumWidth: root.vertical ? -1 : length
    Layout.minimumHeight: root.vertical ? length : -1
    Layout.preferredHeight: root.vertical ? length : -1
    Layout.fillHeight: !root.vertical
    Layout.fillWidth: root.vertical

    acceptedButtons: Qt.LeftButton | Qt.MiddleButton
    hoverEnabled: true
    onClicked: mouse => {
        if (mouse.button === Qt.MiddleButton)
            root.playPause()  // Mittelklick = Play/Pause
        else
            root.expanded = !root.expanded  // Klick = Fenster mit allem
    }

    // Senkrechte Leiste oder nichts zu zeigen: nur das Symbol
    Kirigami.Icon {
        anchors.fill: parent
        visible: !root.hidden && (root.vertical || root.idle)
        source: "jellyfin-client-lite"
        fallback: "media-playback-start"
        active: compact.containsMouse
        opacity: root.np ? 1 : 0.5
    }

    // Zwei Zeilen übereinander: beim Wechsel gleitet die alte nach oben weg
    // und die neue von unten an ihren Platz
    Item {
        id: textArea
        anchors.fill: parent
        anchors.bottomMargin: bar.visible ? bar.height + 1 : 0
        visible: !root.hidden && !root.vertical && !root.idle
        clip: true

        readonly property real restingOpacity:
            root.paused && Plasmoid.configuration.dimWhenPaused ? 0.5 : 1
        onRestingOpacityChanged: if (!slide.running) current.opacity = restingOpacity

        property Item current: lineA
        property Item incoming: lineB
        property string target: root.shownText
        readonly property real distance: Math.max(height * 0.8, Kirigami.Units.gridUnit)
        // Gemächlich gleiten, folgt aber der Animations-Einstellung von Plasma
        readonly property int slideDuration: Kirigami.Units.veryLongDuration * 2

        onTargetChanged: {
            if (slide.running)
                slide.complete()  // schnell hintereinander: erst fertig gleiten
            if (target === current.text)
                return
            const leaving = current
            const arriving = incoming
            arriving.text = target
            arriving.y = distance
            arriving.opacity = 0
            outY.target = leaving
            outFade.target = leaving
            inY.target = arriving
            inFade.target = arriving
            current = arriving
            incoming = leaving
            slide.start()
        }
        Component.onCompleted: lineA.text = target

        LyricLine { id: lineA }
        LyricLine { id: lineB; opacity: 0 }

        ParallelAnimation {
            id: slide
            NumberAnimation {
                id: outY; property: "y"; to: -textArea.distance
                duration: textArea.slideDuration; easing.type: Easing.InOutCubic
            }
            NumberAnimation {
                id: outFade; property: "opacity"; to: 0
                duration: textArea.slideDuration; easing.type: Easing.InCubic
            }
            NumberAnimation {
                id: inY; property: "y"; to: 0
                duration: textArea.slideDuration; easing.type: Easing.InOutCubic
            }
            NumberAnimation {
                id: inFade; property: "opacity"; to: textArea.restingOpacity
                duration: textArea.slideDuration; easing.type: Easing.OutCubic
            }
        }
    }

    component LyricLine: PlasmaComponents.Label {
        width: textArea.width
        height: textArea.height
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        maximumLineCount: 1
        wrapMode: Text.NoWrap
        textFormat: Text.PlainText
        font.bold: Plasmoid.configuration.boldText
    }

    // Wie weit das Lied ist
    Item {
        id: bar
        visible: textArea.visible && Plasmoid.configuration.showProgress && root.duration > 0
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Math.round(Kirigami.Units.smallSpacing / 2)
        height: Math.max(2, Math.round(Kirigami.Units.smallSpacing / 2))

        Rectangle {
            anchors.fill: parent
            radius: height / 2
            color: Kirigami.Theme.textColor
            opacity: 0.15
        }
        Rectangle {
            anchors.left: parent.left
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            width: parent.width * root.progress
            radius: height / 2
            color: Kirigami.Theme.highlightColor
            opacity: root.paused ? 0.6 : 1
        }
    }
}
