# Audio Hub 2.0 — verifica

Verificato il 19 ottobre 2026 sulla PC Hub locale 1.1.4 build 2.

- Regressione layout dentro PluginPageHost reale: 1258×732, 1024×700,
  680×600 e 850×500. I controlli finali sono raggiungibili con lo scroll.
- Mixer per app: sessioni multiple e nuove sessioni, volume numerico/cursore,
  muto, ricerca, preferenze e scorciatoie nel sistema PC Hub.
- Muto totale: ripristino degli stati iniziali, nuovi dispositivi, scorciatoia
  effettivamente simulata nel gestore e prova su tutti gli endpoint Windows.
- DSP: RNNoise reale su rumore sintetico; filtro spettrale (attenuazione rumore
  costante e mantenimento banda voce); gate; bypass; limiter; muto; tempo di
  elaborazione inferiore alla durata dell'audio nei test.
- DLL RNNoise: versione fissata, blob Git e SHA-256 verificati, licenza inclusa.
- WASAPI: acquisizione reale del microfono a 48 kHz esclusivamente in memoria.
- Wizard: download reale del driver dal sito ufficiale; firma Authenticode
  valida del produttore; rifiuto di un file non firmato/invalido.
- Helper di rinomina: compilazione C# verificata. La modifica al dispositivo
  virtuale e il flusso completo non sono stati provati senza il driver installato.
- Aggiornamento V1 → V2: schema ufficiale update.json, caricamento del nuovo
  modulo, preferenza scorciatoia esistente conservata, nuovi default corretti.
- Zip: controllo CRC, componenti e helper inclusi, nessuna cache Python inclusa.

Da completare sul PC dell'utente: installazione manuale VB-CABLE, rinomina del
ritorno, test del cavo incluso nella guida e prova della voce nelle app scelte.
Nessun driver è stato installato durante lo sviluppo. Le modifiche temporanee
ai volumi e al muto delle prove native sono state ripristinate.
