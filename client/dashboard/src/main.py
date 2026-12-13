import os, sys, math
import asyncio
from dataclasses import dataclass, field
from itertools import cycle, islice
import datetime

import flet as ft
import flet_charts as fch
import flet_shadcn_ui as shad
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import numpy as np
import skyproj
from cycler import cycler
from fastdb_client import FASTDBClient

# environment = 'staging'
environment = 'production'

global fdb
def connectFASTDB(environment):
    return FASTDBClient(environment)

def getfinkurl(topic):
    topic = f"filter_{topic.split('fink_')[1].split('_lsst')[0]}"
    return f"https://github.com/astrolabsoftware/fink-filters/blob/master/fink_filters/rubin/livestream/{topic}/filter.py"

TOPIC_SRC_URL = {
    'fink_extragalactic_lt20mag_candidate_lsst' : getfinkurl('fink_extragalactic_lt20mag_candidate_lsst'),
    'fink_extragalactic_new_candidate_lsst' : getfinkurl('fink_extragalactic_new_candidate_lsst'),
    'fink_extragalactic_svom_lsst' : getfinkurl('fink_extragalactic_svom_lsst'),
    'fink_faint_trails_lsst' : getfinkurl('fink_faint_trails_lsst'),
    'fink_fast_transient_gvom_lsst' : getfinkurl('fink_fast_transient_gvom_lsst'),
    'fink_hostless_candidate_lsst' : getfinkurl('fink_hostless_candidate_lsst'),
    'fink_in_tns_lsst' : getfinkurl('fink_in_tns_lsst'),
    'fink_mdwarf_flare_lsst' : getfinkurl('fink_mdwarf_flare_lsst'),
    'fink_most_likely_sn_lsst' : getfinkurl('fink_most_likely_sn_lsst'),
    'fink_remove_unlikely_transients_lsst' : getfinkurl('fink_remove_unlikely_transients_lsst'),
}

SKYIMAGE_URL = "https://storage.googleapis.com/epo_rubintv_data/all_sky_current/all_sky_current.jpg"


# compatibility fix for matplotlib, see flet docs
if hasattr(os, "RTLD_DEEPBIND"):
    _dlopenflags = sys.getdlopenflags()
    sys.setdlopenflags(_dlopenflags | os.RTLD_DEEPBIND)
    try:
        from matplotlib import ft2font  # noqa: F401
    finally:
        sys.setdlopenflags(_dlopenflags)


@ft.observable
@dataclass # need this for flet to properly subscribe to fields
class Database: # Store Database state... and probably other application state like user options
    procvers: list     = field(default_factory=list) #['']
    procveridx: int    = 0 # selected processing version
    brokertopics: dict = field(default_factory=dict) # {"Loading...":""}
    topic_counts: dict = field(default_factory=dict) # {}
    objects: dict = field(default_factory=dict) # {}
    counts: dict       = field(default_factory=dict)
    health: dict   = field(default_factory=dict)
    build: dict    = field(default_factory=dict)
    environment: str   = ""
    is_loading: bool   = True

    def __init__(self) -> None:
        self.environment = environment
        self.procvers = ['']
        self.brokertopics = {"Loading...": ""}
        self.topic_counts = {}
        self.objects = {}
        self.procveridx = 0
        self.health = {
            'checks': {'mongodb': 'loading...', 'postgres': 'loading...'},
            'status': 'loading...'
        }
        self.build = {
            'commit': "loading...",
            'dirty' : True,
            'name'  : "",
            'version': ""
        }
        self.counts = {
            'diaobject'       : 0,
            'diasource'       : 0,
            'diaforcedsource' : 0,
        }
        # fast enough to load in init
        asyncio.create_task(self.update_proc_vers())
        asyncio.create_task(self.update_health())
        asyncio.create_task(self.update_buildinfo())

    async def update_health(self):
        res = fdb.get(f"healthz")
        self.health = res.json()

    async def update_buildinfo(self):
        res = fdb.get("api/build-info")
        self.build = res.json()

    async def update_state(self):
        """For loading slow stuff"""
        self.is_loading = True
        asyncio.create_task(self.update_counts())
        asyncio.create_task(self.update_proc_vers())
        asyncio.create_task(self.update_broker_topics())

        self.is_loading = False

    async def update_counts(self):
        self.counts = {
            'diaobject'       : fdb.post(f"count/object/{self.procvers[0]}")['count'],
            'diasource'       : fdb.post(f"count/source/{self.procvers[0]}")['count'],
            'diaforcedsource' : fdb.post(f"count/forced/{self.procvers[0]}")['count'],
        }

    async def update_proc_vers(self):
        self.procvers = fdb.post("/getprocvers")['procvers']

    async def update_broker_topics(self):
        """Return list of topics we have alerts for (and not all topics being listened to)"""
        bts = fdb.post(f"ltcv/knownbrokertopics/{self.procvers[self.procveridx]}")
        brokertopics = {}

        # [['broker', 'topic'], ...] --> {'broker': ['topic1', 'topic2'], ...}
        for bt in bts:
            if not bt[0] in brokertopics.keys():
                brokertopics[bt[0]] = []
            brokertopics[bt[0]].append(bt[1])
        self.brokertopics = brokertopics
        pv = self.procvers[self.procveridx]
        await asyncio.create_task(self.update_topic_counts())

    async def update_topic_counts(self, write_cache=True, use_cache=True):
        self.is_loading = True
        cachefile = 'topic_counts.npz'
        if use_cache and os.path.isfile(cachefile):
            cached = await asyncio.to_thread(np.load, cachefile, allow_pickle=True)
            # read into self.topic_counts
            for k, v in cached.items():
                b, t = k.strip("()").split(",")
                b = b.strip(); t = t.strip()
                data = v.item()
                self.topic_counts[(b, t)] = data['count']
                self.objects[(b, t)] = data['objects']
            print("Done update_topic_counts")
        elif not use_cache or (use_cache and not os.path.isfile(cachefile)):
            count_tasks = []
            for broker, topics in self.brokertopics.items():
                for topic in topics:
                    count_tasks.append(asyncio.create_task(self.get_objects(broker, topic)))

            # The requests library is synchronous
            cache = {}
            async for c in asyncio.as_completed(count_tasks):
                count, objects, b, t = await c
                self.topic_counts[(b, t)] = count
                self.objects[(b, t)] = objects
                if write_cache:
                    cache[f"({b}, {t})"] = {'count': count, 'objects': objects}
            print("Done update_topic_counts")
            if write_cache:
                np.savez("topic_counts.npz", **cache, allow_pickle=True)
                print("Cached results in topic_counts.npz")


        self.is_loading = False

    async def get_objects(self, broker: str, topic: str):
        pv = self.procvers[self.procveridx]
        objects = fdb.post(
            f'ltcv/sourcesfrombroker/{broker}/{topic}/{pv}',
            json={
                'detected_in_last_days': 300,
            }
        )
        # self.topic_counts[(broker, topic)] = len(objects)
        return len(objects), objects, broker, topic


def metric_card(
    label: str,
    value: str,
    detail: str,
    icon: ft.IconData,
    is_loading: bool = False
) -> ft.Container:
    INK = "#172B4D"
    MUTED = "#718096"
    ACCENT = "#168C83"
    AVERAGE = "#E18B45"
    PAGE_BG = "#F4F7FA"
    CARD_BG = "#FFFFFF"
    BORDER = "#E5EAF0"
    if not is_loading or value:
        valfield = ft.Text(value, size=22, weight=ft.FontWeight.W_700, color=INK)
    else:
        valfield = ft.ProgressRing(width=31, height=31, stroke_width=2)

    return ft.Container(
        col={"xs": 6, "md": 3},
        padding=14,
        bgcolor=CARD_BG,
        border=ft.Border.all(1, BORDER),
        border_radius=14,
        expand=True,
        content=ft.Column(
            spacing=7,
            controls=[
                valfield,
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

def date_to_mjd(date: datetime.date):
    # is this correct?
    mjd = (date - datetime.date(1858, 11, 17)).total_seconds() / 86400
    return int(mjd)

# Pull the live image from the following url
# https://storage.googleapis.com/epo_rubintv_data/all_sky_current/all_sky_current.jpg
# Projections:
# {'hammer': 'Hammer',
# 'mbtfpq': 'McBryde-Thomas Flat Polar Quartic',
# 'cyl': 'Plate Carree',
# 'eqearth': 'Equal Earth',
# 'laea': 'Lambert Azimuthal Equal Area',
# 'moll': 'Mollweide',
# 'obmoll': 'Oblique Mollweide',
# 'gnom': 'Gnomonic'}
def plot_object_summary(objectdata):
    ras, decs = [], []

    fig, axs = plt.subplot_mosaic(
        '''
        A
        B
        ''',
        height_ratios=[3,1],
        layout='constrained'
    )
    sp = skyproj.McBrydeSkyproj(ax=axs['A'])
    ax = sp.ax
    # Set up markers and colors on a pair-wise cycle
    markers = ["o", "v", "^", "<", ">", "s", "p", "P", "X", "D", "*"]
    colors = [
        'tab:blue',
        'tab:orange',
        'tab:green',
        'tab:red',
        'tab:purple',
        'tab:brown',
        'tab:pink',
        'tab:gray',
        'tab:olive',
        'tab:cyan'
    ]
    lcm = math.lcm(len(markers), len(colors))
    paired = list(islice(zip(cycle(markers), cycle(colors)), lcm))
    markers, colors = zip(*paired)
    ax.set_prop_cycle(
        cycler(marker=markers) +
        cycler(color=colors)
    )
    ax.grid(True)

    ax2 = axs['B']
    ax2.set_prop_cycle(
        cycler(marker=markers) +
        cycler(color=colors)
    )

    # print(objectdata.keys())
    i = 0
    vertical_offset = -60
    for (broker, topic), objects in objectdata.items():
        points = [] # [(ra, dec), ...,]
        dates = [] # [mjd1, mdj2...]
        for object in objects.values():
            points.append(
                (
                    object['diasources']['ra'][0],
                    object['diasources']['dec'][0]
                )
            )
            dates.append(object['diasources']['mjd'][0])

        points = np.array(points)
        if len(points) > 0:
            ras = points[:,0]
            decs = points[:,1]

        ### Sky plot
        ax.plot(
            ras,
            decs,
            # 'o',
            linestyle='',
            markersize=5,
            alpha=0.9,
            label=topic
        )


        ### Time series plot
        # Axis, line
        mjd_today = date_to_mjd(datetime.date.today())
        tstart = mjd_today - 10
        t = np.linspace(tstart, mjd_today, 100)
        ax2.set_xlim(tstart, mjd_today)
        ax2.text(tstart, i*vertical_offset+5, topic.strip())
        ax2.plot(t, [i*vertical_offset]*len(t), color='black', linewidth=1, marker='')
        # Data
        ax2.plot(
            dates,
            [i*vertical_offset]*len(dates),
            alpha=0.4,
            linestyle='',
            label=topic
        )
        # ax2.legend(loc="upper left", bbox_to_anchor=(1.02, 1))

        i += 1

    # ax2.axis('off')
    ax2.set_xlabel("MJD")
    ax2.spines[['top', 'right', 'left']].set_visible(False)
    ax2.yaxis.set_visible(False)
    return fig

@ft.component
def DashboardView():
    page = ft.context.page
    def _updatepver(e: ft.Event[ft.Dropdown]):
        dbstate.procveridx = dbstate.procvers.index(e.control.value.lower())

    dbstate, _ = ft.use_state(Database())

    fig = ft.use_memo(
        lambda: plot_object_summary(dbstate.objects),
        dbstate.objects
    )
    plot = ft.SafeArea(
        expand=True,
        content=fch.MatplotlibChartWithToolbar(figure=fig, expand=True),
        height=900,
        # width=600
    )

    ft.use_effect(dbstate.update_state, []) # Effects are run after the component is rendered

    ## Create UI components
    controls = [
        ft.AppBar(
            toolbar_height=100,
            title=ft.Row(
                # alignment=ft.MainAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.ANIMATION),
                    ft.Text("FASTDB", size=20, weight=ft.FontWeight.BOLD),
                    ft.Dropdown(
                        # bgcolor=ft.Colors.AMBER_100,
                        fill_color=ft.Colors.AMBER_100,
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
                    metric_card(
                        "Objects",
                        dbstate.counts['diaobject'],
                        "Transient objects",
                        ft.Icons.DNS,
                        dbstate.is_loading
                    ),
                    metric_card(
                        "Sources",
                        dbstate.counts['diasource'],
                        "Number of alerts",
                        ft.Icons.DNS,
                        dbstate.is_loading
                    ),
                    metric_card(
                        "Forced Sources",
                        dbstate.counts['diaforcedsource'],
                        "Forced Photometry",
                        ft.Icons.DNS,
                        dbstate.is_loading
                    ),
                    ft.Container(
                        content=ft.Image(
                            src=SKYIMAGE_URL,
                            width=100,
                            height=100,
                        ),
                        action=ft.OpenUrl(SKYIMAGE_URL, target=ft.UrlTarget.BLANK)
                    ),
                    ft.Text(
                        (
                            f"status:\t\t\t{dbstate.health['status']}\n"
                            f"mongodb:\t\t{dbstate.health['checks']['mongodb']}\n"
                            f"postgres:   {dbstate.health['checks']['postgres']}\n"
                            f"build info: {dbstate.build['commit'][:8]}\n\n"
                            "← Current all-sky image"

                        ),
                        size=12,
                        weight=ft.FontWeight.BOLD
                    ),
                    ft.ProgressRing() if dbstate.is_loading else ft.Text(""),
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
    ]

    ## Show brokers and topics in a table
    # selections, set_selections = ft.use_state({})
    brokertable_data = [] # list of rows. Rows are a list of values
    def update_topic_selections(e: ft.Event[ft.DataRow]) -> None:
        print(row := e.control, row.data, e.data)
        e.control.selected = e.data

    for broker, topics in dbstate.brokertopics.items():
        for topic in topics:
            url = "" if topic not in TOPIC_SRC_URL else TOPIC_SRC_URL[topic]
            rowselected, set_rowselected = ft.use_state(False) # doesn't really work
            count = (
                ft.ProgressRing(width=15, height=15, stroke_width=2)
                if (broker,topic) not in dbstate.topic_counts else dbstate.topic_counts[(broker,topic)]
            )
            brokertable_data.append(
                ft.DataRow(
                    selected=False,
                    on_select_change=lambda e: print(e.control.data),
                    data=(broker,topic),
                    cells=[
                        ft.DataCell(broker),
                        ft.DataCell(
                            ft.TextButton(
                                content=ft.Text(topic),
                                data=topic,
                                action=ft.OpenUrl(url, target=ft.UrlTarget.BLANK)
                            )
                        ),
                        ft.DataCell(count if type(count) != int else str(count))
                    ]
                )
            )

    broker_cols = ["Broker", "Topic", "Objects"]

    def handle_date_change(e: ft.Event[shad.DateRangePicker]):
        print(e.control.start_value, e.control.end_value)
    today = datetime.date.today()

    controls += [
        ft.Column(
            scroll=ft.ScrollMode.ADAPTIVE,
            expand=True,
            controls=[
                ft.Row(
                    ## Search controls
                    # Cone search (ra, dec, radius)
                    # Min number of detections/ max number of detections
                    # Date range picker
                    expand=True,
                    intrinsic_height=True,
                    controls=[
                        ft.Column(
                            controls=[
                                ft.TextField(label="RA (°)"),
                                ft.TextField(label="Dec. (°)"),
                                ft.TextField(label="Radius (\")")
                            ]
                        ),
                        ft.Column(
                            controls=[
                                ft.RangeSlider(
                                    min=0,
                                    max=10,
                                    start_value=2,
                                    divisions=10,
                                    end_value=7,
                                    label="{value}"
                                )
                                # ft.TextField(label="Min # of detections"),
                                # ft.TextField(label="Max # of detections")
                            ]
                        ),
                        ft.Column(
                            controls=[
                                shad.DateRangePicker(
                                    key="trip",
                                    min_date=datetime.date(2025, 11, 1),
                                    max_date=today,
                                    start_value=today - datetime.timedelta(days=7),
                                    end_value=today,
                                    on_change=handle_date_change,
                                ),
                            ]
                        )
                    ]
                ),
                plot,
                ft.Row(
                    expand=True,
                    controls=[
                        table := ft.DataTable(
                            show_checkbox_column=True,
                            columns=[ft.DataColumn(label=ft.Text(bcol)) for bcol in broker_cols],
                            rows=brokertable_data,
                            data_row_max_height=55,
                            expand=True
                        ),
                    ]
                )
            ]

        )
    ]
    # controls.append(plot)

    return controls


async def main(page: ft.Page):
    global fdb
    fdb = connectFASTDB(environment)
    page.theme_mode = ft.ThemeMode.LIGHT
    # page.theme_mode = ft.ThemeMode.DARK
    page.title = "FASTDB Dashboard"
    page.window.height=1300 # only good on my big monitor
    page.render(DashboardView)


if __name__ == "__main__":
    ft.run(main)
