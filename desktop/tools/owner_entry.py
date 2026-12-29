"""Private stdin/stdout entry for the packaged PCP owner."""

from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from pcp.desktop import main

    main()
