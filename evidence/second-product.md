# The second product runs through the same agents from its registry entry

The product `backlog-triage` is only a registry entry (`registries/products/backlog-triage.yaml`); no code names it. In the submitted week the same agents worked with it (research scores every team against every live product's fit signs; conversation offers the product whose signs match):

* steps whose action names `backlog-triage`: **14** (by agent: {'conversation': 12, 'lead': 2});
* people whose product at the end is each product (`results/submitted/people.json`): {'backlog-triage': 6, 'delivery-harness': 30}; backlog-triage: ['p-atlas-helena', 'p-duo-noah', 'p-ironclad-maria', 'p-pixelnest-ravi', 'p-quillstone-ana', 'p-tundra-lars'];
* claims sent from the backlog-triage entry (`results/submitted/claims_log.json`): **2** (['C1', 'C1']), in these messages:

| message | to | subject | first words |
|---|---|---|---|
| m-out-0010 | zainab@emberanalytics.example | Re: Backlog triage report | Hi Zainab,  The price is USD 300 per report, and a first pilot is USD 300 for a pilot of 1 report. Thank you for your in |
| m-out-0073 | hana@quarryanalytics.example | Re: Backlog triage report | Hi Hana,  Would you like to set up a call to go over this in detail? In Week 2 every rule the harness built from was tra |

* the steps where an agent chose between the products:

| step | agent | action | reason |
|---|---|---|---|
| 00184 | conversation | think | model answered |
| 00186 | conversation | switch_product | their words match backlog-triage's fit signs better than delivery-harness's: offer that product |
| 00209 | conversation | switch_product | their words match delivery-harness's fit signs better than backlog-triage's: offer that product |
| 00501 | conversation | think | model answered |
| 00508 | conversation | think | model answered |
| 00510 | conversation | switch_product | their words match backlog-triage's fit signs better than delivery-harness's: offer that product |
| 00567 | conversation | think | model answered |
| 00569 | conversation | switch_product | their words match backlog-triage's fit signs better than delivery-harness's: offer that product |

`grep -n backlog-triage src/` finds nothing: the agents read the product from the registry.
