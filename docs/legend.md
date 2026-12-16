# Eqiva-Legende für die verschlüsselte Integration

In Home Assistant: **Einstellungen → Geräte & Dienste → eQ-3 Bluetooth Smart Thermostats (10bn) → Konfigurieren**. Die Legende ändert keine Einstellungen.

## Voreinstellungen auf der Thermostatkarte

- **Ohne:** Kein Sonderprogramm; nicht mit der Betriebsart **Aus** verwechseln.
- **Boost:** Vorgegebene Ventilöffnung für die eingestellte Dauer.
- **Eco / Komfort:** Übernimmt die jeweils gespeicherte Solltemperatur.
- **Open:** „Ganz öffnen“ (30 °C im manuellen Modus), ohne Boost-Timer.
- **Abwesend:** Schnellwahl für 30 Tage bei 12 °C. Ein eigenes Enddatum lässt sich über `10bn_eq3btsmart.set_away_until` setzen.

## Anzeigen und Schalter

| HA-Bezeichnung | Bedeutung |
| --- | --- |
| **Display valve opening** | Die Hauptanzeige des Thermostats zeigt die aktuelle Ventilöffnung als Prozentzahl. Sind weitere Hauptanzeigen aktiv, wechseln sich diese ab. |
| **Display valve opening in top bar** | Der obere Balken zeigt die aktuelle Ventilöffnung statt des Wochenplans. Das ist unabhängig von der Prozentanzeige in der Mitte. |
| **Bluetooth advertising interval** | Abstand der Funkmeldungen (0,5 s, 1 s oder 2 s). Home Assistant liest ihn nach einem Neustart automatisch aus. **Read Bluetooth advertising interval** startet eine zusätzliche Abfrage. |
| **Bluetooth Link** | Der Thermostat meldet, dass gerade eine Bluetooth-Verbindung aktiv ist. Eine kurze Verbindung kann zwischen zwei Meldungen liegen und unsichtbar bleiben. |
| **Valve opening** | Gemeldete Ventilöffnung, kein dauerhafter Sollwert. Unter **Boost valve opening** lässt sich die Öffnung für einen zeitbegrenzten Boost einstellen. |
| **Child lock** | Sperrt die Bedienung am Thermostat. Die Steuerung über Home Assistant bleibt möglich. |
| **Room temperature** | Temperatur am Thermostatkopf, nicht zwingend repräsentativ für die Raummitte. |
| **Window open / Window control** | **Window open** ist der gemeldete Fensterzustand. **Window control** startet oder beendet die Absenkung manuell. |
| **Away until** | Vom Thermostat bestätigtes Urlaubsende, wenn der Urlaub über Home Assistant gesetzt wurde. Urlaub, der direkt am Kopf gesetzt wird, kann ohne Enddatum angezeigt werden. |

[Protokoll der Thermostat-Firmware](https://github.com/dbuezas/eq3-custom-fw/blob/13db4246ce3c331770c6116430ffb9c042d78f30/PROTOCOL.md)
