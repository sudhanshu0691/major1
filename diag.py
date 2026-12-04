import traceback, sys, os
os.chdir("E:/New folder/mark")
sys.path.insert(0, "E:/New folder/mark")
try:
    import main
    main.main()
except SystemExit as e:
    print("SystemExit", e.code)
except BaseException as e:
    traceback.print_exc()
    print("CRASH:", type(e).__name__, e)
