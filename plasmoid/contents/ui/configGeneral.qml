import QtQuick
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

KCM.SimpleKCM {
    property alias cfg_widgetWidth: widthSpin.value
    property alias cfg_showTrackWithoutLyrics: trackBox.checked
    property alias cfg_hideWhenIdle: hideBox.checked
    property alias cfg_showProgress: progressBox.checked
    property alias cfg_dimWhenPaused: dimBox.checked
    property alias cfg_boldText: boldBox.checked

    readonly property bool german: Qt.locale().name.startsWith("de")
    function tr(de, en) { return german ? de : en }

    Kirigami.FormLayout {
        QQC2.SpinBox {
            id: widthSpin
            Kirigami.FormData.label: tr("Breite in der Taskleiste (px):", "Width in the panel (px):")
            from: 100
            to: 2000
            stepSize: 20
        }
        QQC2.CheckBox {
            id: trackBox
            text: tr("Ohne zeitgenauen Songtext: Titel – Interpret zeigen",
                     "Without synced lyrics: show title – artist")
        }
        QQC2.CheckBox {
            id: hideBox
            text: tr("Ausblenden, wenn jellyfin-client-lite nicht läuft",
                     "Hide while jellyfin-client-lite is not running")
        }
        QQC2.CheckBox {
            id: progressBox
            text: tr("Fortschrittsbalken unter dem Text", "Progress bar below the text")
        }
        QQC2.CheckBox {
            id: dimBox
            text: tr("Bei Pause abdunkeln", "Dim while paused")
        }
        QQC2.CheckBox {
            id: boldBox
            text: tr("Fett", "Bold")
        }
    }
}
