# Entity Renamer — migration information

## Current transition update

The 4.6.2 Dashboard plugin is a transition update. It retains the existing
4.6.1 card and registry rename workflow; it does not install a backend or
remove your card. **No migration action is required now. Your existing
Dashboard installation and card continue to work; do not remove the installation
or its dashboard resource.**

Entity Renamer is moving to one Home Assistant Integration package containing
the card and backend. After the transition period, the Dashboard listing will
be withdrawn from the HACS catalogue. When the next Entity Renamer update
appears in HACS, make a full Home Assistant backup and follow this guide for
the one-time migration to the Integration.

## Future migration

The integration package and the migration path are still being tested. The
exact steps, compatibility and recovery instructions will be added here after
that path is verified and before the next Entity Renamer HACS update. Until
then, this page does not instruct you to uninstall, replace resources or modify
your configuration.

---

# Entity Renamer — informacje o migracji

## Obecna aktualizacja przejściowa

Plugin Dashboard 4.6.2 jest aktualizacją przejściową. Zachowuje kartę i sposób
zmiany nazw z 4.6.1; nie instaluje backendu ani nie usuwa karty. **Nie musisz
teraz wykonywać migracji. Obecna instalacja Dashboard i karta nadal działają;
nie usuwaj instalacji ani jej zasobu w dashboardzie.**

Entity Renamer przechodzi na jeden pakiet Integration zawierający kartę oraz
backend. Po okresie przejściowym Dashboard zostanie wycofany z katalogu HACS.
Gdy w HACS pojawi się następna aktualizacja Entity Renamer, wykonaj pełną kopię
zapasową Home Assistant i postępuj według tego przewodnika, aby jednorazowo
przejść na Integration.

## Przyszła migracja

Pakiet integracji i ścieżka migracji są nadal testowane. Dokładne kroki,
zgodność oraz instrukcje odzyskiwania zostaną dodane po sprawdzeniu tej ścieżki,
przed następną aktualizacją Entity Renamer w HACS. Do tego czasu ta strona nie
zaleca odinstalowywania, zastępowania zasobów ani zmiany konfiguracji.
