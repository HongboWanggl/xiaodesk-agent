import sys
from collections import deque
def solve():
    input = sys.stdin.readline
    my_s = input().strip()
    my_dict = {"(":")", "[":"]", "{":"}"}
    left = ["(", "[", "{"]
    q = deque([])
    for s in my_s:
        if s in left:
            q.append(s)
        else:
            if not q:
                print("flase")
                return
            temp = q.pop()
            if my_dict[temp] != s:
                print("false")
                return
    if q:
        print("false")
        return
    else:
        print("true")
        return
        



if __name__ == "__main__":
    solve()