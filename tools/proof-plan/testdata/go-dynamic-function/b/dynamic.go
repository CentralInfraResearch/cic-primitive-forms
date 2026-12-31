package cirdynamic

var callback = func() int { return 2 }

func Run() int { return callback() }
