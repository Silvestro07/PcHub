# Audio Hub 2.3 — plugin PC Hub

## Aggiorna Audio Hub già installato
Usa **Audio-Hub-2.1.0-update.zip** da **Impostazioni → Aggiornamenti →
Installa aggiornamento → Scegli .zip…**, poi riavvia PC Hub. Il formato aggiornamento
evita il rifiuto "plugin già esistente" della pagina Plugin. Le preferenze del
plugin rimangono nella stessa posizione. Compatibile con PC Hub 1.1.4 build 2.

Il formato update della PC Hub viene rimosso dal core quando l'app riceve una
versione successiva: conserva anche il pacchetto sorgente per reinstallare il
plugin se un futuro aggiornamento della Hub non lo include.

## Prima installazione
Se Audio Hub non è mai stato installato, usa **Audio-Hub-2.1.0.zip** dalla pagina
**Plugin → Installa da .zip**. Non caricare entrambi i pacchetti.

## Mixer e scorciatoie
- Scheda **Mixer app**: volume e muto per app. Una riga controlla tutte le sessioni
  della stessa applicazione; le nuove sessioni possono ereditare le preferenze.
  Non viene forzato continuamente il volume modificato dal mixer di Windows.
- Le applicazioni compaiono dopo aver aperto una sessione audio. Aggiorna o avvia
  un brano/video se non sono ancora in elenco. Il mixer mostra anche app in pausa
  se l'opzione è attiva; i flussi esclusivi/protetti non sempre sono controllabili.
- **Muto totale** silenzia tutte le uscite e tutti i microfoni disponibili, incluso
  il flusso elaborato. Al secondo clic ripristina gli stati precedenti, anche se
  qualche dispositivo era già muto. I nuovi dispositivi vengono inclusi al
  successivo aggiornamento. Arrestando il plugin, gli stati vengono ripristinati.
- I suoni distinguono attivazione e disattivazione; puoi disabilitarli o regolarne
  il volume nelle preferenze. I microfoni vengono silenziati subito, le uscite
  dopo il breve segnale. Il flusso virtuale rimane aperto e invia silenzio.
- **Ctrl+Alt+F10**: muto totale / ripristino.
- **Ctrl+Alt+M**: muto del microfono predefinito di Windows.
- **Scorciatoie e preferenze**: 16 azioni assegnabili. Comprendono volume e muto
  di uscita/microfono/app selezionata, cambio dispositivi, avvio/arresto del flusso,
  bypass e cambio filtro, aggiornamento. Una combinazione vuota è disabilitata.
  Le combinazioni già occupate sono segnalate dal sistema della PC Hub.
- Per i tre comandi dell'app, scegli prima **App per le scorciatoie** nel mixer.
- Puoi cambiare passo volume, frequenza aggiornamento, righe compatte, app in
  pausa, memorizzazione volumi, filtro, intensità, guadagno, gate e buffer.

## Soundboard e tasto anti-rumore (2.2–2.3)
- Scheda **Soundboard**: aggiungi file **WAV** (PCM 8/16/24/32 bit o float, qualsiasi
  frequenza, massimo 10 minuti). Il file viene copiato nei dati del plugin.
- Per ogni suono: nome, volume (cursore o numero, 0–200%), **secondo di inizio e di fine**
  (fine 0 = fino alla fine del file), prova e tasto.
- Premendo di nuovo il tasto di un suono in riproduzione puoi scegliere se **fermarlo**
  (predefinito) o **farlo ripartire** da capo.
- **Senti anche tu i suoni**: una copia viene riprodotta sull'uscita predefinita di Windows
  (cuffie/casse) con un volume separato. Non viene mai inviata al cavo virtuale, per
  evitare anelli. Con il microfono virtuale fermo i suoni si sentono solo in cuffia.
- I suoni vengono mixati nel microfono virtuale **dopo** il filtro anti-rumore, quindi
  non vengono alterati. Rispettano il Muto totale. Volume verso il microfono e volume in
  cuffia si regolano nella stessa scheda.
- Tasti: qualsiasi tasto o combinazione (anche senza Ctrl/Alt, anche più tasti normali).
  Dopo averla premuta hai **10 secondi per confermarla**; se non confermi resta il tasto
  precedente. Le combinazioni già usate da un altro suono vengono rifiutate.
  I tasti non vengono bloccati: arrivano anche al gioco o all'app in primo piano.
- **Tasto anti-rumore**: modalità *Premi per attivare / disattivare* oppure
  *Tieni premuto per disattivare* (la soppressione torna attiva al rilascio).

## Crea il microfono virtuale
1. Apri **Microfono e filtri → Configura il driver del microfono virtuale**.
2. Premi **Scarica e verifica**: il driver VB-CABLE viene scaricato esclusivamente
   via HTTPS dal sito del produttore. L'installer deve avere firma Authenticode
   valida e un editore VB-Audio / Vincent Burel riconosciuto. Il file viene
   ricontrollato prima dell'apertura. Se la verifica fallisce, non viene aperto.
3. Premi **Apri installer verificato**. Windows chiederà conferma amministratore.
   Completa l'installazione manualmente e riavvia il PC se richiesto dal produttore.
   Audio Hub non installa driver in silenzio e non lo include nel proprio ZIP.
4. Aggiorna i dispositivi. Scegli il microfono reale, **CABLE Input** come
   destinazione di riproduzione, **CABLE Output** come ritorno di registrazione.
   Non usare il ritorno del cavo come sorgente: creerebbe un anello audio.
5. Il nome proposto è **Audio Hub Microphone**. Modificalo come preferisci e premi
   **Applica nome in Windows**. Se serve, Windows chiederà conferma per rinominare
   solo il dispositivo scelto. Il nuovo nome è confermato rileggendolo da Windows.
   Windows può mostrarlo come **CABLE Output (Audio Hub Microphone)**: il prefisso
   del driver rimane, il nome tra parentesi è personalizzabile.
6. Premi **Verifica collegamento del cavo**: viene inviato un breve segnale
   sintetico al cavo e verificato il suo ritorno. Non viene usato il microfono
   fisico per questo test e non viene salvato alcun file audio.
7. Completata la selezione, il microfono si avvia automaticamente. Il comando
   **Avvia microfono virtuale** permette anche l'avvio manuale. In Discord/gioco/app,
   seleziona il nuovo microfono del cavo. Il filtro non agisce sulle app che
   continuano a selezionare direttamente il microfono fisico.

Il cambio uscita nella scheda Mixer imposta il dispositivo predefinito per
audio e comunicazioni. App con dispositivi esplicitamente assegnati possono
richiedere una selezione manuale o il riavvio della riproduzione.

## Filtri inclusi
- **DeepFilterNet3 · qualità voce**: nuovo filtro principale, modello neurale
  full-band locale. Richiede più risorse di RNNoise; intensità e bypass regolabili.
  L'aggiornamento 2.1 lo seleziona al primo avvio senza cambiare gli altri valori.
- **RNNoise · CPU leggero, modello full**: alternativa più leggera. Modello Xiph
  compilato per Windows x64; riferimenti alla versione, hash e licenza inclusi.
- **Spettrale adattivo**: alternativa per rumore costante, fruscio e ventole.
- **Gate leggero**: attenua nelle pause sotto una soglia regolabile. Non elimina
  il rumore mentre parli; è l'opzione più semplice.
- **Nessun filtro / bypass**: mantiene il percorso verso il microfono virtuale.

La resa dipende da microfono, voce e ambiente; non è una classifica misurata di
tutti i soppressori esistenti. Se noti artefatti, abbassa l'intensità o disattiva
il secondo soppressore eventualmente attivo nell'app di chiamata.

Elaborazione locale a 48 kHz. Dispositivi e buffer si applicano al prossimo
avvio del flusso; gli altri parametri si applicano durante l'uso. Il buffer scambia
ritardo con stabilità: aumentalo se senti interruzioni, riducilo per meno latenza.
Non migliora direttamente il filtro. Se un dispositivo sparisce, viene ritentata
la connessione alla stessa coppia di dispositivi quando ritorna disponibile.
L'opzione **Microfono sempre attivo con PC Hub** è attiva di default. Il comando
Ferma sospende il flusso fino a un riavvio manuale o al prossimo avvio del plugin.
I livelli prima e dopo il filtro aiutano a distinguere un microfono senza segnale
da un gate troppo alto. Non viene scelto automaticamente un altoparlante come
destinazione del microfono.

## Componenti e limiti verificabili
Windows 10/11 x64, runtime PC Hub con NumPy (presente nella versione locale
1.1.4 build 2). Nessun pip o servizio online necessario per il funzionamento;
la rete serve solo se premi il download del driver. Nessuna registrazione o
trascrizione audio. Dopo la configurazione il microfono viene letto automaticamente
mentre PC Hub è aperta, se l'opzione di avvio automatico è abilitata.

I componenti nativi vengono controllati con SHA-256 prima del caricamento.
Questo controllo rileva file corrotti/modificati rispetto al pacchetto, non
costituisce una garanzia assoluta di sicurezza. Driver, rinomina e percorso nativo
sono stati verificati sul PC di sviluppo; verifica anche la selezione nelle app.

DeepFilterNet: MIT OR Apache-2.0, https://github.com/Rikorose/DeepFilterNet.
Bridge Windows: https://github.com/Rygtx/DeepFilterNet-GUI, release v2026.4.2.1;
modello incluso, riferimenti e licenze in bin/DeepFilter-source.json e bin/LICENSE-DeepFilter*.

RNNoise: BSD-3-Clause, sorgente originale https://github.com/xiph/rnnoise
Build x64: https://github.com/yyyutakaaa/Muted, commit/versioni in bin/RNNoise-source.json.
PortAudio: MIT, build non-ASIO distribuita da python-sounddevice, licenze in bin/.
VB-CABLE: software del produttore, termini e download su https://vb-audio.com/Cable/.

Audio Hub usa Core Audio per mixer/dispositivi. Il cambio del dispositivo
predefinito usa PolicyConfig, interfaccia desktop non documentata da Microsoft;
gli errori vengono mostrati invece di segnalare un successo non verificato.
