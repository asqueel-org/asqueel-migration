# Asqueel Migration decisioni e ripartenza

Passaggio di contesto del 12 ottobre 2026 alla chat **Pulisci asqueel migration**. Il motore è già stato modificato e verificato: il lavoro parte dalla revisione della PR 18 e dalla pulizia del progetto, preservando il contratto con Asqueel e DB Manager.

## Responsabilità delle tre chat

| Chat | Repository | Responsabilità |
| --- | --- | --- |
| **Pulisci asqueel migration** | `asqueel-org/asqueel-migration` | Motore, schema normalizzato, validazione, diff, SQL, adapter, esecuzione, test e documentazione del migratore |
| **Esamina il repository** nel checkout DB Manager | `asqueel-org/asqueel-dbmanager` | App Kajenn, OpenAPI/MCP, amministrazione, backup/ripristino, task e distribuzione del servizio |
| Chat Asqueel di origine | `asqueel-org/asqueel` | Core, compilatore, query, runtime, driver e integrazione come consumer del migratore |

Le dipendenze vanno da Asqueel al migratore e dal manager al migratore e a Kajenn. Il motore non dipende dal manager né da Kajenn. I cambiamenti di contratto richiedono verifiche sui consumer, senza spostarne automaticamente l’implementazione in questa chat.

## Decisioni concordate

- Il servizio diventa un repository separato, **asqueel-dbmanager**, pubblico nell’organizzazione asqueel-org. Il nome più ampio comprende migrazioni, backup, ripristino e utilità.
- Il manager è un’app Kajenn: OpenAPI e MCP derivano dalle stesse route; i lavori lunghi usano i task del framework.
- Il migratore resta una libreria autonoma e conserva la logica delle migrazioni, la CLI e i produttori JSON/XML. Non deve implementare protocolli HTTP/MCP, autenticazione del servizio o backup completi dei database.
- Lo schema desiderato accetta JSON serializzato oppure un dizionario Python: deserializzazione nel primo caso, copia profonda nel secondo. L’input del chiamante resta invariato.
- Ogni preparazione parte da una copia di lavoro nuova della sorgente privata, così il filtro delle capability non impoverisce le preparazioni successive e gli avvisi restano ripetibili.

## Correzione del quoting già unita

[Issue 16](https://github.com/asqueel-org/asqueel-migration/issues/16) chiusa dalla [PR 17](https://github.com/asqueel-org/asqueel-migration/pull/17), unita con commit `33b6dfbb4a4656ffea599dd15ab2e0d4054fcf6e`.

Gli identificatori contenenti doppi apici potevano passare la validazione e generare SQL invalido. La correzione centralizza il quoting in `src/asqueel_migration/_sql.py` e lo applica a writer, reader, adapter e costruzione dei comandi, inclusi PK, FK, estensioni e conversioni. Le espressioni SQL fornite dall’autore restano espressioni e non vengono quotate come identificatori.

`tests/test_identifier_quoting.py` contiene 14 casi di regressione, inclusi round-trip PostgreSQL/SQLite e controlli sui writer dei quattro backend. Preservare questi test durante la pulizia. Il quoting di colonne PK, nomi dei vincoli PK ed estensioni cambia intenzionalmente il testo SQL generato.

## PR attuale del migratore

[PR 18](https://github.com/asqueel-org/asqueel-migration/pull/18), branch `feat/dbmanager-extraction`, commit `a74f71b99c2b082f081f78c1671fd466cadc2d23`. Al controllo del 12 ottobre 2026 risulta **aperta, unibile e con CI interamente verde**. Nessun merge o rilascio della 0.2 è stato effettuato da questa attività.

La PR prepara la versione **0.2.0** e comprende:

1. `SqlMigrator(db, structure=...)`: ingresso validato per JSON normalizzato serializzato o dizionario.
2. Isolamento dell’assegnazione storica `ormStructure` e nuova copia a ogni `extractOrm()`.
3. Azzeramento dei comandi memorizzati quando cambia la sorgente e quando si ricostruisce il piano.
4. `plan_migration()` e `apply_migration()` in `service.py`, esportati dall’API pubblica.
5. Rimozione dell’app `EditorApp`, dell’extra `app`, dei test HTTP/MCP e delle dipendenze Kajenn/genro-routes dal motore.
6. Conservazione degli helper XML di `editor_service.py`, con chiusura delle connessioni anche in caso di errore.
7. Test, README, changelog e CI aggiornati.

## Contratti da preservare e punti da revisionare

**Input e copie.** Il difetto iniziale era la mutazione dell’input da parte di `applyCapabilities()`: riutilizzando una struttura tra backend si potevano perdere metadati; ripetendo la preparazione potevano sparire gli avvisi. La sorgente privata deve restare completa. Il getter `ormStructure` espone oggi la copia di lavoro: modificarla direttamente non aggiorna la sorgente. Per cambiare lo schema occorre riassegnarlo. La perdita dell’identità dell’oggetto precedente è una variazione intenzionale e documentata del contratto.

**Formato.** Il JSON normalizzato del migratore è diverso dal JSON semplificato di `JsonStructureProducer`. Non confondere i due ingressi. Il nuovo parametro `structure` valida il contratto; l’assegnazione storica conserva il percorso compatibile per i produttori esistenti.

**Piani.** `plan_migration(database, structure, allow_removals=False)` restituisce `plan_id`, `sql`, `warnings`, `skipped` ed `empty`. L’impronta include la destinazione, le strutture corrente/desiderata e i comandi. `apply_migration(..., expected_plan=...)` ricalcola il piano e rifiuta piani superati o operazioni non supportate; dopo l’esecuzione restituisce esito e confronto residuo.

**Connessioni.** Nelle funzioni generiche `service.py` il database è di proprietà del chiamante, che ne gestisce la chiusura. Gli helper XML aprono invece le proprie connessioni e devono chiuderle. Mantenere esplicita questa differenza.

**Atomicità.** L’identificativo del piano rileva variazioni ma non blocca DDL concorrenti esterne. Il manager aggiunge un advisory lock cooperativo per le proprie operazioni; non trasferire automaticamente questa politica nella libreria. La creazione del database è separata dalla transazione DDL. PostgreSQL, SQLite e SQL Server seguono il contratto atomico dei rispettivi adapter; MySQL resta best-effort. `verified: false` non significa rollback di operazioni già eseguite.

## Consumer e ordine di integrazione

| PR | Stato al passaggio | Dipendenza |
| --- | --- | --- |
| [DB Manager 1](https://github.com/asqueel-org/asqueel-dbmanager/pull/1) | Aperta, codice iniziale già implementato | Richiede il motore `>=0.2.0,<0.3.0`; CI fissata al commit `a74f71b` |
| [Asqueel 10](https://github.com/asqueel-org/asqueel/pull/10) | Aperta, compatibilità già verificata | Amplia il vincolo a `>=0.1.2,<0.3` e aggiorna i pin sorgente di sviluppo |

Il manager espone già migrazioni, connessione, backup/ripristino PostgreSQL e task tramite OpenAPI e MCP. Il suo documento di contesto si trova in `/Users/gporcari/Sviluppo/asqueel/asqueel-dbmanager/docs/decisioni-e-ripartenza.md`; quella chat ne ha confermato la lettura e ha riconfermato i 13 test.

Pubblicare il motore 0.2 prima del manager, verificando prima la compatibilità Asqueel. Finché la release non esiste, conservare la distinzione tra pin sorgente verificato e pacchetto installabile da indice pubblico. Il passaggio di contesto non è una richiesta di merge o release.

## Mappa minima per la pulizia

| File o area | Funzione |
| --- | --- |
| `migrator.py` | Sorgente, copia di lavoro e orchestrazione |
| `service.py` | Piano, controllo della revisione ed esecuzione verificata |
| `validation.py`, `structures.py`, `schemas/` | Contratto normalizzato e validazione |
| `diff_engine.py`, `command_builder.py`, `executor.py` | Confronto, SQL e applicazione |
| `readers/`, `writers/`, `adapters/` | Implementazioni dei backend |
| `_sql.py` | Quoting comune degli identificatori |
| `json_producer.py`, `xml_producer.py`, `editor_service.py`, `cli.py` | Ingressi e interfacce Python/CLI conservati |
| `tests/test_service.py`, `test_capabilities.py`, `test_identifier_quoting.py` | Regressioni delle modifiche recenti |

Una pulizia può verificare docstring rimaste legate al vecchio ORM extractor, chiarezza dei confini, contratti pubblici e debito di tipizzazione. Queste sono aree da esaminare, non un’autorizzazione a riscrivere il motore o rimuovere compatibilità senza verifica.

## Verifiche e ambiente riproducibile

- Suite completa del pre-push: **399 superati, 5 saltati**, inclusi PostgreSQL, SQLite, MySQL e SQL Server; copertura complessiva riportata 89%.
- Suite nell’ambiente temporaneo con MySQL/SQL Server esclusi: **387 superati, 6 saltati, 6 deselezionati**. I conteggi dipendono dal profilo; non sommarli.
- Consumer Asqueel contro il nuovo motore: **868 superati, 1 saltato**, incluse integrazioni PostgreSQL.
- DB Manager: **13 superati**, anche su wheel installate in ambiente pulito, con ripristino e verifica di righe reali.
- Ruff, build wheel/sdist e `scripts/check_distribution.py` superati. CI Python 3.10–3.13 e integrazioni dei quattro backend verdi.
- Mypy: **12 segnalazioni preesistenti** nell’ambiente del motore, attualmente non bloccanti. Non presentare il controllo dei tipi come pulito.

L’ambiente usato per l’audit è `/tmp/asqueel-repo-audit-env`; quello delle wheel è `/tmp/asqueel-dbmanager-wheel-env`. Sono temporanei e ricreabili. Un comando usato dal checkout del migratore è:

```bash
PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  /tmp/asqueel-repo-audit-env/bin/python -m pytest \
  -q -o addopts='' -m 'not mysql and not mssql'
```

Per PostgreSQL i test avviano un database temporaneo oppure usano le variabili `GNR_TEST_PG_*`. La sandbox può impedire l’avvio del server temporaneo: distinguere questo blocco ambientale da un fallimento del codice. Per attivare esplicitamente la copertura con l’autoload disabilitato, il modulo è `pytest_cov.plugin`.

## Stato locale e prossima azione

Checkout: `/Users/gporcari/Sviluppo/asqueel/asqueel-migration`. Il branch è già quello della PR 18. `PATTERNS_DISABLED` è un file non tracciato preesistente: non eliminarlo né includerlo nei commit della pulizia senza chiarirne lo scopo.

Questo documento è stato aggiunto localmente per il passaggio e non è incluso nel commit `a74f71b`. Non sono state modificate implementazione o history durante questo trasferimento.

Prossimo passo: leggere il documento, verificare lo stato locale e prendere in carico revisione della PR 18 e pulizia del migratore. Riportare al proprietario eventuali decisioni nuove che cambiano il contratto con i consumer. Il problema di allocazione quadratica dei parametri `IN` appartiene invece ad Asqueel core e rimane nella chat di origine.
