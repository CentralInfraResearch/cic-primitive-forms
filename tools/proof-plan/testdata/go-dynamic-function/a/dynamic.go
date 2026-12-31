package cirdynamic

var callback = func() int { return 1 }

func Run() int { return callback() }
