import argparse
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]

JAVA_START = """import java.util.Arrays;
import java.util.Locale;
import java.util.Random;
import com.anylogic.engine.Point;

public class ArticleExperiment {
    int activeDesks = 3, permanentStaff, visitorsPerShift = -1, staffPlan = 3, cabinsCount = 3;
    int warehouseCapacity = 1200, initialStockLimit = 600, hallLimit = 10;
    boolean visualFloor, peakDemand = true, returnsFirst = true;
    int[] customStaffHours;
    double[] hourlyArrivals = {10, 10, 22, 22, 22, 30, 30, 30, 58, 58, 58, 28};

    double time() { return now; }
    // Presentation methods are inactive because visualFloor is false.
    static class Client {
        int number, carriedOrderSize;
        boolean isReturning, leaving;
        void jumpTo(int x, int y) {}
        void walkTo(int x, int y, double seconds) {}
        void queueAt(int x, int y, double heading, int accessX, int accessY) {}
        void offFloor() {}
    }
    static class Clerk {
        int number, carrySize, trolleyLoad;
        boolean onFloor, isCourier;
        void jumpTo(int x, int y) {}
        void walkTo(int x, int y) {}
        void walkTo(int x, int y, double seconds) {}
    }
    static class ParcelBox {
        boolean onShelf, unpacking;
        double loadHeight;
        void jumpTo(int x, int y) {}
        void placeAt(int x, int y, boolean active) {}
    }
    Client add_clients() { return new Client(); }
    Clerk add_clerks() { return new Clerk(); }
    ParcelBox add_parcels() { return new ParcelBox(); }
    void remove_parcels(ParcelBox box) {}
    void remove_clerks(Clerk clerk) {}
    void remove_clients(Client client) {}

    int beforePeakUnavailable, peakUnavailable, afterPeakUnavailable;
"""

JAVA_END = """
    static final String METRIC_COLUMNS =
        "start,seed,arrivals,served,balked,abandoned,unavailable,before17,peak17to20,wait,loss,"
        + "completion,boxes17,late_batches,util,peak_util,paid_hours,after20,boxes_end";

    static void report(int start, int seed, double deliveryHour, String series) {
        ArticleExperiment model = new ArticleExperiment();
        model.customStaffHours = new int[12];
        Arrays.fill(model.customStaffHours, 0, 8, 2);
        Arrays.fill(model.customStaffHours, 8, 12, 3);
        Arrays.fill(model.customStaffHours, start, start + 2, 3);
        if (Arrays.stream(model.customStaffHours).sum() != 30) {
            throw new IllegalStateException("Scheduled staffing must total 30 person-hours");
        }
        model.deliveryTimes[1] = deliveryHour * HOUR;
        model.initializePvz(new Random(seed));

        int[] backlog = new int[49];
        int sample = 0;
        int events = 0;
        while (!model.completed) {
            double at = model.nextPvzDeadline();
            if (!Double.isFinite(at) || at < model.now || ++events > 30000) {
                throw new IllegalStateException("Invalid event time");
            }
            while (sample < backlog.length && at > sample * 900) {
                backlog[sample++] = model.boxesLeft();
            }
            model.advancePvz(at);
        }
        while (sample < backlog.length) {
            backlog[sample++] = model.boxesLeft();
        }
        if (model.unavailable != model.beforePeakUnavailable + model.peakUnavailable + model.afterPeakUnavailable) {
            throw new IllegalStateException("Unavailable-order counts do not match");
        }

        if (series.equals("delivery-sensitivity")) {
            System.out.printf(Locale.ROOT, "%.1f,", deliveryHour);
        }
        double completion = model.arrivals == 0 ? 0 : 100.0 * model.served / model.arrivals;
        System.out.printf(Locale.ROOT,
            "%d,%d,%d,%d,%d,%d,%d,%d,%d,%.8f,%.8f,%.8f,%d,%d,%.8f,%.8f,%.8f,%d,%d%n",
            start, seed, model.arrivals, model.served, model.balked, model.abandoned, model.unavailable,
            model.beforePeakUnavailable, model.peakUnavailable, model.deskMinutes(), model.lossPercent(),
            completion, backlog[32], model.lateBatches(), model.utilization(), model.peakUtilization(),
            model.paidSeconds / HOUR, model.afterPeakUnavailable, model.boxesLeft());

        if (series.equals("paired-comparison")) {
            System.err.printf(Locale.ROOT, "%d,%d", start, seed);
            for (int count : backlog) {
                System.err.print("," + count);
            }
            System.err.println();
        }
    }

    public static void main(String[] args) {
        String series = args[0];
        switch (series) {
            case "window-search":
                System.out.println(METRIC_COLUMNS);
                for (int seed = 2026121201; seed <= 2026121400; seed++) {
                    for (int start = 0; start <= 6; start++) {
                        report(start, seed, 6.5, series);
                    }
                }
                break;
            case "paired-comparison":
                System.out.println(METRIC_COLUMNS);
                System.err.print("start,seed");
                for (int minute = 9 * 60; minute <= 21 * 60; minute += 15) {
                    System.err.printf(Locale.ROOT, ",boxes_%02d%02d", minute / 60, minute % 60);
                }
                System.err.println();
                for (int seed = 2026122001; seed <= 2026122300; seed++) {
                    report(6, seed, 6.5, series);
                    report(1, seed, 6.5, series);
                }
                break;
            case "delivery-sensitivity":
                System.out.println("delivery," + METRIC_COLUMNS);
                for (int seed = 2026122401; seed <= 2026122600; seed++) {
                    for (double deliveryHour : new double[]{4.5, 6.5}) {
                        report(4, seed, deliveryHour, series);
                        report(6, seed, deliveryHour, series);
                    }
                }
                break;
            default:
                throw new IllegalArgumentException("Unknown experiment: " + series);
        }
    }
}
"""


def build_java():
    model = ET.parse(ROOT / "model" / "PVZ_Main.alp")
    logic = model.findtext(".//ActiveObjectClass[Name='Main']/AdditionalClassCode")
    anchor = "            unavailable++;"
    if logic is None or logic.count(anchor) != 1:
        raise ValueError("The included PVZ_Main.alp is required for reproduction.")
    # Count failed stock checks by arrival period without changing event times or random draws.
    observation = """
            if (now < 8 * HOUR) beforePeakUnavailable++;
            else if (now < 11 * HOUR) peakUnavailable++;
            else afterPeakUnavailable++;
"""
    return JAVA_START + logic.replace(anchor, anchor + observation) + JAVA_END


def main():
    parser = argparse.ArgumentParser(description="Reproduce the parcel pickup point experiments.")
    parser.add_argument("--anylogic", type=Path, required=True, help="AnyLogic 8.9.10 installation directory")
    parser.add_argument("--output", type=Path, default=ROOT / "experiments" / "output")
    args = parser.parse_args()
    binaries = args.anylogic / "jre" / "bin"
    suffix = ".exe" if os.name == "nt" else ""
    java = binaries / f"java{suffix}"
    javac = binaries / f"javac{suffix}"
    jars = sorted(
        jar for plugin in (args.anylogic / "plugins").glob("com.anylogic.engine*")
        for jar in ([plugin] if plugin.suffix == ".jar" else plugin.rglob("*.jar"))
    )
    if not java.is_file() or not javac.is_file() or not jars:
        parser.error("Java tools or the AnyLogic engine were not found in the installation directory.")

    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="pvz-article-") as temp:
        source = Path(temp) / "ArticleExperiment.java"
        source.write_text(build_java(), encoding="utf-8")
        engine = os.pathsep.join(map(str, jars))
        subprocess.run(
            [javac, "-encoding", "UTF-8", "-cp", engine, "-d", temp, source],
            check=True,
        )
        command = [java, "-Xmx512m", "-cp", temp + os.pathsep + engine, "ArticleExperiment"]
        for series in ("window-search", "paired-comparison", "delivery-sensitivity"):
            result = subprocess.run(command + [series], check=True, capture_output=True, text=True, encoding="utf-8")
            (args.output / f"{series}.csv").write_text(result.stdout, encoding="utf-8")
            if series == "paired-comparison":
                (args.output / "receiving-trace.csv").write_text(result.stderr, encoding="utf-8")
            print(f"Finished {series}")


if __name__ == "__main__":
    main()
