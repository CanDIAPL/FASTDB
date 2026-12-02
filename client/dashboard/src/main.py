import numpy as np
from dataclasses import dataclass, field
import flet as ft
from fastdb_client import FASTDBClient
import asyncio

environment = 'staging'
# environment = 'production'
fdb = FASTDBClient(environment)

@ft.observable
class Database: # Store Database state... and probably other application state like user options
    procvers: list     = ['']
    procveridx: int    = 0 # selected processing version
    brokertopics: dict = {"Loading...":""}
    counts: dict       = {
        'diaobject'       : 0,
        'diasource'       : 0,
        'diaforcedsource' : 0,
    }
    environment: str   = ""
    is_loading: bool   = True

    def __init__(self) -> None:
        self.environment = environment
        asyncio.create_task(self.update_proc_vers()) # fast enough to load in init
        self.procveridx = 0

    async def update_state(self):
        """For loading slow stuff"""
        self.is_loading = True
        await asyncio.create_task(self.update_proc_vers())
        await asyncio.create_task(self.update_broker_topics())
        await asyncio.create_task(self.update_counts())
        self.is_loading = False

    async def update_counts(self):
        self.counts = {
            'diaobject'       : fdb.post(f"count/object/{self.procvers[0]}")['count'],
            'diasource'       : fdb.post(f"count/source/{self.procvers[0]}")['count'],
            'diaforcedsource' : fdb.post(f"count/forced/{self.procvers[0]}")['count'],
        }

    # def update_pver(e: ft.Event[ft.Dropdown]):
    #     State['procveridx'] = State['procvers'].index(e.control.value.lower())

    async def update_proc_vers(self):
        self.procvers = fdb.post("/getprocvers")['procvers']

    async def update_broker_topics(self, pv=environment):
        """Return list of topics we have alerts for (and not all topics being listened to)"""
        bts = fdb.post(f"ltcv/knownbrokertopics/{self.procvers[self.procveridx]}")
        # cached
        # bts = [['Fink', 'fink_uniform_sample_lsst'], ['LaunchedFink', 'fink_extragalactic_new_candidate_lsst'], ['LaunchedFink', 'fink_remove_unlikely_transients_lsst']]
        brokertopics = {}

        # [['broker', 'topic'], ...] --> {'broker': ['topic1', 'topic2'], ...}
        for bt in bts:
            if not bt[0] in brokertopics.keys():
                brokertopics[bt[0]] = []
            brokertopics[bt[0]].append(bt[1])
        self.brokertopics = brokertopics

def metric_card(label: str, value: str, detail: str, icon: ft.IconData) -> ft.Container:
    INK = "#172B4D"
    MUTED = "#718096"
    ACCENT = "#168C83"
    AVERAGE = "#E18B45"
    PAGE_BG = "#F4F7FA"
    CARD_BG = "#FFFFFF"
    BORDER = "#E5EAF0"
    return ft.Container(
        col={"xs": 6, "md": 3},
        padding=14,
        bgcolor=CARD_BG,
        border=ft.Border.all(1, BORDER),
        border_radius=14,
        content=ft.Column(
            spacing=7,
            controls=[
                ft.Text(value, size=22, weight=ft.FontWeight.W_700, color=INK),
                # ft.Text(label, size=12, weight=ft.FontWeight.W_700, color=INK, max_lines=2),
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    spacing=4,
                    controls=[
                        ft.Text(label, size=12, weight=ft.FontWeight.W_700, color=INK),
                        ft.Icon(icon, size=16, color=ACCENT),
                    ],
                ),
            ],
        ),
    )

@ft.component
def DashboardView():
    def _updatepver(e: ft.Event[ft.Dropdown]):
        dbstate.procveridx = dbstate.procvers.index(e.control.value.lower())

    ## Load state SLOWWW AF
    dbstate, _ = ft.use_state(Database())
    ft.use_effect(dbstate.update_state, []) # Effects are run after the component is rendered

    ## Create UI components
    controls = [
        ft.AppBar(
            title=ft.Row(
                # alignment=ft.MainAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.ANIMATION),
                    ft.Text("FASTDB", size=20, weight=ft.FontWeight.BOLD),
                    ft.ProgressRing() if dbstate.is_loading else ft.Text("")
                ]
            ),
            # bgcolor=ft.Colors.RED_ACCENT,
            actions=[
                ft.IconButton(
                    ft.Icons.REFRESH,
                    on_click=dbstate.update_state
                )
            ],
        ),
        ## Select Processing Version
        ft.SafeArea(
            content=ft.Dropdown(
                # bgcolor=ft.Colors.AMBER_100,
                fill_color=ft.Colors.AMBER_100,
                # value=State['procvers'][0],
                value=dbstate.procvers[0],
                filled=True,
                key="procver_dropdown",
                editable=False,
                label="Processing Version:",
                options=[
                    ft.DropdownOption(
                        key=pv, text=pv.capitalize()
                    )
                    for pv in dbstate.procvers
                ],
                on_select=_updatepver
            ),
        ),
        ## Database Counts
        ft.ResponsiveRow(
            spacing=12,
            run_spacing=12,
            controls=[
                metric_card(
                    "Objects",
                    dbstate.counts['diaobject'],
                    "Transient objects",
                    ft.Icons.DNS,
                ),
                metric_card(
                    "Sources",
                    dbstate.counts['diasource'],
                    "Number of alerts",
                    ft.Icons.DNS,
                ),
                metric_card(
                    "Forced Sources",
                    dbstate.counts['diaforcedsource'],
                    "Forced Photometry",
                    ft.Icons.DNS,
                ),
            ]
        )
    ]


    ## Show brokers and topics
    brokercontrols = []
    for broker, topics in dbstate.brokertopics.items():
        brokercontrols.append(
            ft.Text(broker, size=18, weight=ft.FontWeight.BOLD)
        )
        for topic in topics:
            brokercontrols.append(
                ft.Text(f"   \t{topic}", weight=ft.FontWeight.W_400)
            )
    controls.append(
        ft.Column(
            width=400,
            height=120,
            spacing=2,
            controls=brokercontrols
        )
    )

    return controls


def main(page: ft.Page):
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme_mode = ft.ThemeMode.LIGHT
    page.title = "FASTDB Dashboard"
    # page.add(ft.ProgressRing())
    yield
    # page.appbar = ft.AppBar(
    #     title=ft.Row(
    #         alignment=ft.MainAxisAlignment.CENTER,
    #         controls=[
    #             ft.Icon(ft.Icons.ANIMATION),
    #             ft.Text("FASTDB", size=20, weight=ft.FontWeight.BOLD),
    #         ]
    #     ),
    #     # bgcolor=ft.Colors.RED_ACCENT,
    #     actions=[
    #         ft.IconButton(
    #             ft.Icons.REFRESH,
    #             # on_click=dbstate.update_counts()
    #         )
    #     ],
    # )
    page.render(DashboardView)


if __name__ == "__main__":
    # objects = fdb.post(
    #         'ltcv/sourcesfrombroker/Fink/fink_remove_unlikely_transients_lsst/staging',
    #         json={
    #             'detected_in_last_days': 300,
    #         }
    #     )
    # print(len(objects))
    ft.run(main)
